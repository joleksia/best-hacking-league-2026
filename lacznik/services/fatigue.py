"""Fatigue score, shift eligibility and the dynamic shift re-arranger.

Fatigue (0-100) is the worst of three ratios, so the reason is always explainable:
    work       = hours worked in the last 24 h / MAX_HOURS_24H        (default 12 h)
    continuous = hours worked without a >= 1 h break / MAX_CONTINUOUS_H (default 8 h)
    self       = (self-reported level 1..5 - 1) / 4, if reported in the last 12 h
    fatigue    = round(100 * min(1, max(work, continuous, self)))
Levels: green < 50 <= amber < 80 <= red. Limits are configurable defaults, not science:
they are loosely based on the EU Working Time Directive (11 h daily rest, break after
6 h), which does not legally cover volunteers. Tune them with your team.

Shift eligibility uses the *projected* fatigue at the end of the shift, counting hours
already worked plus every shift the person is already assigned to.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from .. import config, db, logbook
from ..i18n import local, t
from . import ServiceError, notify
from .people import actor_lang, require_supervisor, skill_level

Interval = tuple[datetime, datetime]


def level_of(score: int) -> str:
    if score >= config.FATIGUE_RED:
        return "red"
    if score >= config.FATIGUE_AMBER:
        return "amber"
    return "green"


# ---------------------------------------------------------------- timeline helpers
def _union(intervals: list[Interval]) -> list[Interval]:
    """Union of intervals, so overlapping ones are never counted twice."""
    out: list[Interval] = []
    for s, e in sorted(intervals):
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def _overlap_hours(intervals: list[Interval], start: datetime, end: datetime) -> float:
    total = 0.0
    for s, e in _union(intervals):
        lo, hi = max(s, start), min(e, end)
        if hi > lo:
            total += (hi - lo).total_seconds() / 3600
    return total


def _merge(intervals: list[Interval]) -> list[Interval]:
    """Merge intervals separated by less than BREAK_GAP_H (a short pause is not a break)."""
    out: list[Interval] = []
    gap = timedelta(hours=config.BREAK_GAP_H)
    for s, e in sorted(intervals):
        if out and s - out[-1][1] < gap:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def _continuous_at(intervals: list[Interval], at: datetime) -> float:
    for s, e in _merge(intervals):
        if s <= at <= e:
            return (at - s).total_seconds() / 3600
    return 0.0


def _worked(conn: sqlite3.Connection, person_id: int, now: datetime, since_h: float = 7 * 24) -> list[Interval]:
    """Time worked so far. Work sessions (check-in/out) where they exist; otherwise the schedule:
    most volunteers never open the portal, so the past part of a shift they are assigned to counts
    as worked unless a session for that shift exists. When someone is swapped out or relieved
    mid-shift, the part already worked is stored as a session (see _keep_worked_part)."""
    since = db.ts(now - timedelta(hours=since_h))
    out: list[Interval] = []
    for r in db.rows(conn, """SELECT starts_at, ends_at FROM work_sessions WHERE person_id = ?
                              AND (ends_at IS NULL OR ends_at > ?)""", (person_id, since)):
        s = db.parse_ts(r["starts_at"])
        e = db.parse_ts(r["ends_at"]) if r["ends_at"] else now
        if e > s:
            out.append((s, min(e, now) if r["ends_at"] is None else e))
    for r in db.rows(conn, """SELECT s.starts_at, s.ends_at FROM shift_assignments a JOIN shifts s ON s.id = a.shift_id
                              WHERE a.person_id = ? AND a.status IN ('assigned', 'done') AND s.starts_at < ?
                              AND s.ends_at > ? AND NOT EXISTS (SELECT 1 FROM work_sessions w
                              WHERE w.person_id = a.person_id AND w.shift_id = s.id)""",
                     (person_id, db.ts(now), since)):
        s, e = db.parse_ts(r["starts_at"]), min(db.parse_ts(r["ends_at"]), now)
        if e > s:
            out.append((s, e))
    return out


def current_shift(conn: sqlite3.Connection, person_id: int, now: datetime | None = None) -> int | None:
    """The shift the person is working now: the checked-in one, else a running assigned shift."""
    now = now or db.utcnow()
    open_s = _open_session(conn, person_id)
    if open_s and open_s["shift_id"]:
        return open_s["shift_id"]
    return db.scalar(conn, """SELECT s.id FROM shift_assignments a JOIN shifts s ON s.id = a.shift_id
                              WHERE a.person_id = ? AND a.status = 'assigned' AND s.starts_at <= ? AND s.ends_at > ?
                              ORDER BY s.starts_at LIMIT 1""", (person_id, db.ts(now), db.ts(now)))


def on_duty(conn: sqlite3.Connection, person_id: int, now: datetime | None = None) -> bool:
    return _open_session(conn, person_id) is not None or current_shift(conn, person_id, now) is not None


def _keep_worked_part(conn: sqlite3.Connection, shift_id: int, person_id: int, now: datetime) -> None:
    """Before an assignment of a running shift is cancelled, store the part already worked as a
    session (if there is no check-in for it), so fatigue keeps counting those hours."""
    sh = db.row(conn, "SELECT project_id, starts_at, ends_at FROM shifts WHERE id = ?", (shift_id,))
    if not sh or db.parse_ts(sh["starts_at"]) >= now:
        return
    if db.scalar(conn, "SELECT 1 FROM work_sessions WHERE person_id = ? AND shift_id = ?", (person_id, shift_id)):
        return
    db.insert(conn, "work_sessions", {"person_id": person_id, "project_id": sh["project_id"], "shift_id": shift_id,
                                      "starts_at": sh["starts_at"],
                                      "ends_at": db.ts(min(now, db.parse_ts(sh["ends_at"])))})


def rest_until(conn: sqlite3.Connection, person_id: int, start: datetime, now: datetime | None = None,
               exclude_shift_id: int | None = None) -> datetime | None:
    """If the last work block before `start` was long (>= REST_AFTER_H) and the person went off
    duty (gap >= BREAK_GAP_H), they need MIN_REST_H of rest: returns when that rest ends, if it is
    after `start`. Short pauses are handled by the continuous-work limit instead."""
    now = now or db.utcnow()
    before = [(s, min(e, start)) for s, e in _timeline(conn, person_id, now, exclude_shift_id) if s < start]
    blocks = [b for b in _merge(before) if b[1] <= start]
    if not blocks:
        return None
    s, e = blocks[-1]
    gap = start - e
    if gap < timedelta(hours=config.BREAK_GAP_H) or e - s < timedelta(hours=config.REST_AFTER_H):
        return None
    until = e + timedelta(hours=config.MIN_REST_H)
    return until if until > start else None


def _open_session(conn: sqlite3.Connection, person_id: int) -> dict | None:
    return db.row(conn, "SELECT * FROM work_sessions WHERE person_id = ? AND ends_at IS NULL "
                        "ORDER BY starts_at DESC LIMIT 1", (person_id,))


def _planned(conn: sqlite3.Connection, person_id: int, now: datetime,
             exclude_shift_id: int | None = None) -> list[Interval]:
    """Future parts of shifts the person is assigned to (not yet worked)."""
    out: list[Interval] = []
    for r in db.rows(conn, """SELECT s.id, s.starts_at, s.ends_at FROM shift_assignments a
                              JOIN shifts s ON s.id = a.shift_id
                              WHERE a.person_id = ? AND a.status = 'assigned' AND s.ends_at > ?""",
                     (person_id, db.ts(now))):
        if exclude_shift_id and r["id"] == exclude_shift_id:
            continue
        s, e = db.parse_ts(r["starts_at"]), db.parse_ts(r["ends_at"])
        s = max(s, now)
        if e > s:
            out.append((s, e))
    return out


def _self_ratio(person: dict, at: datetime) -> float:
    if not person.get("self_fatigue") or not person.get("self_fatigue_at"):
        return 0.0
    reported = db.parse_ts(person["self_fatigue_at"])
    if at - reported > timedelta(hours=12) or at < reported - timedelta(minutes=1):
        return 0.0
    return (int(person["self_fatigue"]) - 1) / 4


def _score(hours_24h: float, continuous_h: float, self_ratio: float) -> tuple[int, str]:
    parts = {
        "work": hours_24h / config.MAX_HOURS_24H,
        "continuous": continuous_h / config.MAX_CONTINUOUS_H,
        "self": self_ratio,
    }
    driver = max(parts, key=parts.get)
    return round(100 * min(1.0, max(parts.values()))), driver


# ---------------------------------------------------------------- public API
def fatigue(conn: sqlite3.Connection, person_id: int, now: datetime | None = None) -> dict:
    now = now or db.utcnow()
    person = db.row(conn, "SELECT * FROM people WHERE id = ?", (person_id,))
    worked = _worked(conn, person_id, now)
    h24 = _overlap_hours(worked, now - timedelta(hours=24), now)
    cont = _continuous_at(worked, now)
    sr = _self_ratio(person, now)
    score, driver = _score(h24, cont, sr)
    return {
        "person_id": person_id, "score": score, "level": level_of(score), "driver": driver,
        "hours_24h": round(h24, 1), "continuous_h": round(cont, 1),
        "self": person.get("self_fatigue") if sr else None,
        "hours_7d": round(_overlap_hours(worked, now - timedelta(days=7), now), 1),
        "on_duty": on_duty(conn, person_id, now),
    }


def _timeline(conn: sqlite3.Connection, person_id: int, now: datetime,
              exclude_shift_id: int | None = None) -> list[Interval]:
    """Worked time so far + the rest of a shift in progress + future assigned shifts."""
    worked = _worked(conn, person_id, now)
    open_s = _open_session(conn, person_id)
    extra: list[Interval] = []
    # an open session that belongs to a shift is expected to last until that shift ends
    if open_s and open_s["shift_id"] and open_s["shift_id"] != exclude_shift_id:
        sh_end = db.scalar(conn, "SELECT ends_at FROM shifts WHERE id = ?", (open_s["shift_id"],))
        if sh_end and db.parse_ts(sh_end) > now:
            extra.append((now, db.parse_ts(sh_end)))
    return worked + extra + _planned(conn, person_id, now, exclude_shift_id)


def _metrics(person: dict, timeline: list[Interval], at: datetime) -> dict:
    h24 = _overlap_hours([iv for iv in timeline if iv[0] < at], at - timedelta(hours=24), at)
    cont = _continuous_at([iv for iv in timeline if iv[0] < at], at)
    score, driver = _score(h24, cont, _self_ratio(person, at))
    return {"score": score, "level": level_of(score), "driver": driver, "hours_24h": round(h24, 1),
            "continuous_h": round(cont, 1)}


def projected(conn: sqlite3.Connection, person_id: int, start: datetime, end: datetime,
              now: datetime | None = None, exclude_shift_id: int | None = None) -> dict:
    """Fatigue at the end of a hypothetical shift [start, end] (includes the shift itself).
    An 8 h shift always ends near 100 % on the continuous ratio: that is expected, which is why
    eligibility uses the hard hour limits plus fatigue at the *start* (see check_assignment)."""
    now = now or db.utcnow()
    person = db.row(conn, "SELECT * FROM people WHERE id = ?", (person_id,))
    timeline = _timeline(conn, person_id, now, exclude_shift_id) + [(max(start, now), end)]
    return _metrics(person, timeline, end)


def at_start(conn: sqlite3.Connection, person_id: int, start: datetime, now: datetime | None = None,
             exclude_shift_id: int | None = None) -> dict:
    """Fatigue at the moment a shift would start (without that shift)."""
    now = now or db.utcnow()
    person = db.row(conn, "SELECT * FROM people WHERE id = ?", (person_id,))
    return _metrics(person, _timeline(conn, person_id, now, exclude_shift_id), max(start, now))


def shift(conn: sqlite3.Connection, shift_id: int) -> dict | None:
    sh = db.row(conn, """SELECT s.*, sk.name AS skill_name, sk.code AS skill_code, st.name AS site_name,
                         st.team_id AS site_team_id FROM shifts s
                         LEFT JOIN skills sk ON sk.id = s.required_skill_id LEFT JOIN sites st ON st.id = s.site_id
                         WHERE s.id = ?""", (shift_id,))
    if sh:
        sh["assigned"] = db.rows(conn, """SELECT a.*, p.full_name FROM shift_assignments a
                                          JOIN people p ON p.id = a.person_id
                                          WHERE a.shift_id = ? AND a.status = 'assigned' ORDER BY p.full_name""",
                                 (shift_id,))
    return sh


def check_assignment(conn: sqlite3.Connection, sh: dict, person_id: int, now: datetime | None = None,
                     ignore_existing: bool = True) -> dict:
    """Hard constraints for putting `person_id` on shift `sh`. Returns violations (codes) and the projection."""
    now = now or db.utcnow()
    start, end = db.parse_ts(sh["starts_at"]), db.parse_ts(sh["ends_at"])
    person = db.row(conn, "SELECT * FROM people WHERE id = ?", (person_id,))
    violations: list[str] = []
    if not person or not person["active"]:
        return {"ok": False, "violations": ["inactive"], "projected": None, "at_start": None, "skill_level": 0}
    if person["status"] == "unavailable":
        violations.append("unavailable")
    windows = db.rows(conn, "SELECT starts_at, ends_at FROM availability WHERE person_id = ?", (person_id,))
    if windows and not any(db.parse_ts(w["starts_at"]) <= start and db.parse_ts(w["ends_at"]) >= end
                           for w in windows):
        violations.append("outside_availability")
    lvl = skill_level(conn, person_id, sh.get("required_skill_id"), db.ts(end))
    if lvl == 0:
        violations.append("no_skill")
    for iv in _planned(conn, person_id, now, exclude_shift_id=sh["id"] if ignore_existing else None):
        if iv[0] < end and iv[1] > start:
            violations.append("overlap")
            break
    excl = sh["id"] if ignore_existing else None
    proj = projected(conn, person_id, start, end, now, exclude_shift_id=excl)
    start_f = at_start(conn, person_id, start, now, exclude_shift_id=excl)
    if proj["hours_24h"] > config.MAX_HOURS_24H + 1e-6:
        violations.append("hours_24h")
    if proj["continuous_h"] > config.MAX_CONTINUOUS_H + 1e-6:
        violations.append("continuous")
    if start_f["score"] >= config.FATIGUE_RED:
        violations.append("fatigue_red")
    if rest_until(conn, person_id, start, now, exclude_shift_id=excl):
        violations.append("rest")
    # taking this shift must not push a later assigned shift over the limits
    with_shift = _timeline(conn, person_id, now, excl) + [(max(start, now), end)]
    for s2, e2 in _planned(conn, person_id, now, exclude_shift_id=excl):
        if s2 >= start and (s2, e2) != (max(start, now), end):
            m = _metrics(person, with_shift, e2)
            if m["hours_24h"] > config.MAX_HOURS_24H + 1e-6 or m["continuous_h"] > config.MAX_CONTINUOUS_H + 1e-6:
                violations.append("later_shift")
                break
    return {"ok": not violations, "violations": violations, "projected": proj, "at_start": start_f,
            "skill_level": lvl}


def _score_candidate(conn: sqlite3.Connection, sh: dict, person: dict, chk: dict, now: datetime) -> float:
    start_f = chk["at_start"] or {"score": 100}
    skill_part = 40 * min(chk["skill_level"], 3) / 3
    rest_part = 30 * (1 - start_f["score"] / 100)
    hours_7d = _overlap_hours(_worked(conn, person["id"], now), now - timedelta(days=7), now)
    load_part = 15 * (1 - min(hours_7d, 40) / 40)
    langs = (person.get("languages") or "").split(",")
    lang_part = 10.0 if (not sh.get("language") or sh["language"] in langs) else 0.0
    team_part = 5.0 if sh.get("site_team_id") and person.get("team_id") == sh["site_team_id"] else 0.0
    return round(skill_part + rest_part + load_part + lang_part + team_part, 1)


def candidates_for_window(conn: sqlite3.Connection, starts_at: str, ends_at: str, skill_id: int | None = None,
                          language: str | None = None, limit: int = 8, now: datetime | None = None) -> list[dict]:
    """Ranked candidates for a shift that does not exist yet (used before calling people out)."""
    sh = {"id": 0, "starts_at": starts_at, "ends_at": ends_at, "required_skill_id": skill_id,
          "language": language, "site_team_id": None, "assigned": []}
    return _rank(conn, sh, limit, now or db.utcnow())


def candidates_for_shift(conn: sqlite3.Connection, shift_id: int, limit: int = 8,
                         now: datetime | None = None) -> list[dict]:
    now = now or db.utcnow()
    sh = shift(conn, shift_id)
    if not sh:
        raise ServiceError("shift not found")
    return _rank(conn, sh, limit, now)


def _rank(conn: sqlite3.Connection, sh: dict, limit: int, now: datetime) -> list[dict]:
    assigned = {a["person_id"] for a in sh["assigned"]}
    out = []
    for p in db.rows(conn, "SELECT * FROM people WHERE active = 1 AND role = 'volunteer'"):  # supervisors coordinate
        if p["id"] in assigned:
            continue
        chk = check_assignment(conn, sh, p["id"], now)
        out.append({
            "person_id": p["id"], "name": p["full_name"], "role": p["role"], "languages": p["languages"],
            "eligible": chk["ok"], "violations": chk["violations"], "projected": chk["projected"],
            "at_start": chk["at_start"], "skill_level": chk["skill_level"],
            "score": _score_candidate(conn, sh, p, chk, now),
        })
    out.sort(key=lambda c: (not c["eligible"], -c["score"]))
    return out[:limit]


def assign(conn: sqlite3.Connection, shift_id: int, person_id: int, actor: dict, *, by: str | None = None,
           force: bool = False, reason: str = "") -> int:
    """Put a person on a shift. Hard constraints apply; a human staff member may force with a reason."""
    require_supervisor(actor, actor_lang(actor))
    sh = shift(conn, shift_id)
    if not sh:
        raise ServiceError("shift not found")
    if any(a["person_id"] == person_id for a in sh["assigned"]):
        raise ServiceError(t("err_already_assigned", actor_lang(actor)))
    chk = check_assignment(conn, sh, person_id)
    if not chk["ok"]:
        if not force or actor.get("is_ai"):
            raise ServiceError(t("err_constraints", actor_lang(actor),
                                 v=", ".join(t("v_" + v, actor_lang(actor)) for v in chk["violations"])))
    name = db.scalar(conn, "SELECT full_name FROM people WHERE id = ?", (person_id,))
    with db.tx(conn):
        aid = db.insert(conn, "shift_assignments", {"shift_id": shift_id, "person_id": person_id,
                                                    "assigned_by": by or str(actor.get("id"))})
        text = t("log_shift_assigned", "pl", name=name, shift=sh["title"], start=local(sh["starts_at"]))
        if force and not chk["ok"]:
            text += " " + t("log_forced", "pl", v=", ".join(chk["violations"]), reason=reason or "-")
        log_id = logbook.add(conn, "people", text, project_id=sh["project_id"], actor_id=actor.get("id"),
                             actor_label=actor.get("full_name"),
                             data={"shift_id": shift_id, "person_id": person_id, "projected": chk["projected"]})
    notify.send(conn, [person_id], "n_shift_assigned", link="/me", log_id=log_id, shift=sh["title"],
                start=local(sh["starts_at"]))
    return aid


def unassign(conn: sqlite3.Connection, shift_id: int, person_id: int, actor: dict, reason: str = "") -> None:
    require_supervisor(actor, actor_lang(actor))
    sh = shift(conn, shift_id)
    with db.tx(conn):
        _keep_worked_part(conn, shift_id, person_id, db.utcnow())
        cur = conn.execute("UPDATE shift_assignments SET status = 'cancelled' WHERE shift_id = ? AND person_id = ? "
                           "AND status = 'assigned'", (shift_id, person_id))
        if cur.rowcount == 0:
            raise ServiceError(t("err_not_assigned", actor_lang(actor)))
        name = db.scalar(conn, "SELECT full_name FROM people WHERE id = ?", (person_id,))
        log_id = logbook.add(conn, "people", t("log_shift_unassigned", "pl", name=name, shift=sh["title"],
                                               reason=reason or "-"),
                             project_id=sh["project_id"], actor_id=actor.get("id"), actor_label=actor.get("full_name"))
    notify.send(conn, [person_id], "n_shift_removed", log_id=log_id, shift=sh["title"], reason=reason or "-")


def swap(conn: sqlite3.Connection, shift_id: int, from_person_id: int, to_person_id: int, actor: dict,
         reason: str = "", by: str | None = None) -> dict:
    """Replace one person on a shift with another, atomically. Notifies both and the team leader."""
    require_supervisor(actor, actor_lang(actor))
    sh = shift(conn, shift_id)
    if not sh or not any(a["person_id"] == from_person_id for a in sh["assigned"]):
        raise ServiceError(t("err_not_assigned", actor_lang(actor)))
    chk = check_assignment(conn, sh, to_person_id)
    if not chk["ok"]:
        raise ServiceError(t("err_constraints", actor_lang(actor),
                             v=", ".join(t("v_" + v, actor_lang(actor)) for v in chk["violations"])))
    from_name = db.scalar(conn, "SELECT full_name FROM people WHERE id = ?", (from_person_id,))
    to_name = db.scalar(conn, "SELECT full_name FROM people WHERE id = ?", (to_person_id,))
    with db.tx(conn):
        _keep_worked_part(conn, shift_id, from_person_id, db.utcnow())
        conn.execute("UPDATE shift_assignments SET status = 'cancelled' WHERE shift_id = ? AND person_id = ? "
                     "AND status = 'assigned'", (shift_id, from_person_id))
        db.insert(conn, "shift_assignments", {"shift_id": shift_id, "person_id": to_person_id,
                                              "assigned_by": by or str(actor.get("id"))})
        log_id = logbook.add(conn, "people", t("log_shift_swap", "pl", a=from_name, b=to_name, shift=sh["title"],
                                               reason=reason or "-"),
                             project_id=sh["project_id"], actor_id=actor.get("id"), actor_label=actor.get("full_name"),
                             data={"shift_id": shift_id, "from": from_person_id, "to": to_person_id,
                                   "projected_to": chk["projected"]})
    notify.send(conn, [from_person_id], "n_shift_relieved", level="warning", link="/me", log_id=log_id,
                shift=sh["title"], reason=reason or "-")
    notify.send(conn, [to_person_id], "n_shift_assigned", level="warning", link="/me", log_id=log_id,
                shift=sh["title"], start=local(sh["starts_at"]))
    leaders = {r["leader_id"] for r in db.rows(
        conn, "SELECT leader_id FROM teams WHERE id IN (SELECT team_id FROM people WHERE id IN (?, ?))",
        (from_person_id, to_person_id)) if r["leader_id"]}
    staff = set(notify.supervisor_ids(conn, sh["project_id"])) | leaders
    notify.send(conn, staff - {from_person_id, to_person_id}, "n_shift_swap_staff", level="warning",
                link=f"/projects/{sh['project_id']}/shifts", log_id=log_id, a=from_name, b=to_name, shift=sh["title"])
    return {"log_id": log_id, "from": from_name, "to": to_name}


def check_in(conn: sqlite3.Connection, person_id: int, actor: dict, shift_id: int | None = None) -> int:
    if actor.get("id") != person_id:
        require_supervisor(actor, actor_lang(actor))
    if _open_session(conn, person_id):
        raise ServiceError(t("err_already_on_duty", actor_lang(actor)))
    project_id = None
    if shift_id:
        project_id = db.scalar(conn, "SELECT project_id FROM shifts WHERE id = ?", (shift_id,))
    else:
        project_id = db.scalar(conn, "SELECT id FROM projects WHERE status = 'active' ORDER BY id LIMIT 1")
    with db.tx(conn):
        sid = db.insert(conn, "work_sessions", {"person_id": person_id, "project_id": project_id,
                                                "shift_id": shift_id, "starts_at": db.ts()})
        conn.execute("UPDATE people SET status = 'on_shift' WHERE id = ?", (person_id,))
        name = db.scalar(conn, "SELECT full_name FROM people WHERE id = ?", (person_id,))
        logbook.add(conn, "people", t("log_check_in", "pl", name=name), project_id=project_id,
                    actor_id=actor.get("id"), actor_label=actor.get("full_name"))
    return sid


def check_out(conn: sqlite3.Connection, person_id: int, actor: dict, reason: str = "") -> None:
    if actor.get("id") != person_id:
        require_supervisor(actor, actor_lang(actor))
    s = _open_session(conn, person_id)
    if not s:
        raise ServiceError(t("err_not_on_duty", actor_lang(actor)))
    with db.tx(conn):
        conn.execute("UPDATE work_sessions SET ends_at = ? WHERE id = ?", (db.ts(), s["id"]))
        conn.execute("UPDATE people SET status = 'available' WHERE id = ?", (person_id,))
        if s["shift_id"]:
            conn.execute("UPDATE shift_assignments SET status = 'done' WHERE shift_id = ? AND person_id = ? "
                         "AND status = 'assigned'", (s["shift_id"], person_id))
        name = db.scalar(conn, "SELECT full_name FROM people WHERE id = ?", (person_id,))
        logbook.add(conn, "people", t("log_check_out", "pl", name=name, reason=reason or "-"),
                    project_id=s["project_id"], actor_id=actor.get("id"), actor_label=actor.get("full_name"))


def shifts(conn: sqlite3.Connection, project_id: int | None = None, hours_ahead: float = 36,
           include_past_h: float = 2) -> list[dict]:
    now = db.utcnow()
    sql = """SELECT s.*, sk.name AS skill_name, st.name AS site_name FROM shifts s
             LEFT JOIN skills sk ON sk.id = s.required_skill_id LEFT JOIN sites st ON st.id = s.site_id
             WHERE s.ends_at > ? AND s.starts_at < ?"""
    params: list[Any] = [db.ts(now - timedelta(hours=include_past_h)), db.ts(now + timedelta(hours=hours_ahead))]
    if project_id:
        sql += " AND s.project_id = ?"
        params.append(project_id)
    out = db.rows(conn, sql + " ORDER BY s.starts_at", params)
    for sh in out:
        sh["assigned"] = []
        for a in db.rows(conn, """SELECT a.person_id, p.full_name FROM shift_assignments a JOIN people p
                                  ON p.id = a.person_id WHERE a.shift_id = ? AND a.status = 'assigned'""", (sh["id"],)):
            a["projected"] = projected(conn, a["person_id"], db.parse_ts(sh["starts_at"]),
                                       db.parse_ts(sh["ends_at"]), now, exclude_shift_id=sh["id"])
            sh["assigned"].append(a)
        sh["missing"] = max(0, sh["headcount"] - len(sh["assigned"]))
    return out


def call_out(conn: sqlite3.Connection, project_id: int, title: str, count: int, starts_at: str, ends_at: str,
             actor: dict, *, skill_id: int | None = None, language: str | None = None,
             site_id: int | None = None, location: str = "", by: str | None = None) -> dict:
    """Create a shift for `count` people and fill it with the best eligible candidates (hard rules
    re-checked for each). Returns who was assigned and how many are still missing."""
    require_supervisor(actor, actor_lang(actor))
    full_title = title.strip() + (f" — {location.strip()}" if location and location.strip() else "")
    sid = create_shift(conn, {"project_id": project_id, "site_id": site_id, "title": full_title,
                              "starts_at": starts_at, "ends_at": ends_at, "required_skill_id": skill_id,
                              "language": language, "headcount": count}, actor)
    assigned: list[str] = []
    for c in candidates_for_shift(conn, sid, limit=count + 15):
        if len(assigned) >= count:
            break
        if not c["eligible"]:
            continue
        try:
            assign(conn, sid, c["person_id"], actor, by=by, reason=title)
            assigned.append(c["name"])
        except ServiceError:
            continue
    short = count - len(assigned)
    log_id = logbook.add(conn, "people", t("log_call_out", "pl", title=full_title, n=len(assigned), need=count,
                                           names=", ".join(assigned) or "-"),
                         project_id=project_id, actor_id=actor.get("id"), actor_label=actor.get("full_name"),
                         data={"shift_id": sid, "assigned": assigned, "short": short})
    if short > 0:
        notify.send(conn, notify.supervisor_ids(conn, project_id), "n_call_out_short", level="warning",
                    link=f"/projects/{project_id}/shifts", log_id=log_id, title=full_title, short=short, need=count)
    return {"shift_id": sid, "assigned": assigned, "short": short, "log_id": log_id}


def create_shift(conn: sqlite3.Connection, data: dict, actor: dict) -> int:
    require_supervisor(actor, actor_lang(actor))
    start, end = db.parse_ts(data["starts_at"]), db.parse_ts(data["ends_at"])
    if not start or not end or end <= start:
        raise ServiceError(t("err_bad_times", actor_lang(actor)))
    with db.tx(conn):
        sid = db.insert(conn, "shifts", {
            "project_id": int(data["project_id"]), "site_id": int(data["site_id"]) if data.get("site_id") else None,
            "title": data.get("title") or "Dyżur", "starts_at": db.ts(start), "ends_at": db.ts(end),
            "required_skill_id": int(data["required_skill_id"]) if data.get("required_skill_id") else None,
            "language": data.get("language") or None, "headcount": max(1, int(data.get("headcount") or 1)),
        })
        logbook.add(conn, "people", t("log_shift_created", "pl", title=data.get("title") or "Dyżur",
                                      start=local(start)), project_id=int(data["project_id"]),
                    actor_id=actor.get("id"), actor_label=actor.get("full_name"))
    return sid


def board(conn: sqlite3.Connection, now: datetime | None = None) -> list[dict]:
    """Everyone who works shifts, with fatigue now and their next assignment."""
    now = now or db.utcnow()
    out = []
    for p in db.rows(conn, """SELECT p.*, tm.name AS team_name FROM people p LEFT JOIN teams tm ON tm.id = p.team_id
                              WHERE p.active = 1 AND (p.role = 'volunteer' OR EXISTS (
                                  SELECT 1 FROM work_sessions w WHERE w.person_id = p.id AND (w.ends_at IS NULL
                                  OR w.ends_at > ?)) OR EXISTS (SELECT 1 FROM shift_assignments a JOIN shifts s
                                  ON s.id = a.shift_id WHERE a.person_id = p.id AND a.status = 'assigned'
                                  AND s.ends_at > ?)) ORDER BY p.full_name""", (db.ts(now - timedelta(hours=24)), db.ts(now))):
        f = fatigue(conn, p["id"], now)
        nxt = db.row(conn, """SELECT s.id, s.title, s.starts_at, s.ends_at FROM shift_assignments a
                              JOIN shifts s ON s.id = a.shift_id WHERE a.person_id = ? AND a.status = 'assigned'
                              AND s.ends_at > ? ORDER BY s.starts_at LIMIT 1""", (p["id"], db.ts(now)))
        if nxt:
            nxt["projected"] = projected(conn, p["id"], db.parse_ts(nxt["starts_at"]), db.parse_ts(nxt["ends_at"]),
                                         now, exclude_shift_id=nxt["id"])
        out.append({"person": p, "fatigue": f, "next_shift": nxt})
    out.sort(key=lambda r: -r["fatigue"]["score"])
    return out


def watch(conn: sqlite3.Connection, horizon_h: float = 12, now: datetime | None = None) -> list[dict]:
    """Find fatigue problems and a proposed fix for each:
    - 'relieve': someone on duty now is red -> end their duty, name a replacement for their shift
    - 'swap': an upcoming assignment would break a limit -> best eligible replacement
    Returns issues; nothing is changed here."""
    now = now or db.utcnow()
    issues: list[dict] = []
    seen: set[tuple] = set()
    for r in db.rows(conn, """SELECT a.person_id, a.shift_id, s.starts_at, s.ends_at, s.title, s.project_id,
                              p.full_name FROM shift_assignments a JOIN shifts s ON s.id = a.shift_id
                              JOIN people p ON p.id = a.person_id
                              WHERE a.status = 'assigned' AND s.ends_at > ? AND s.starts_at < ?
                              ORDER BY s.starts_at""", (db.ts(now), db.ts(now + timedelta(hours=horizon_h)))):
        sh = shift(conn, r["shift_id"])
        chk = check_assignment(conn, sh, r["person_id"], now)
        if chk["ok"]:
            continue
        key = (r["shift_id"], r["person_id"])
        if key in seen:
            continue
        seen.add(key)
        cands = [c for c in candidates_for_shift(conn, r["shift_id"], limit=5, now=now) if c["eligible"]]
        issues.append({
            "kind": "swap", "shift_id": r["shift_id"], "shift": r["title"], "starts_at": r["starts_at"],
            "project_id": r["project_id"], "person_id": r["person_id"], "person": r["full_name"],
            "violations": chk["violations"], "projected": chk["projected"],
            "replacement": cands[0] if cands else None,
        })
    # people on duty right now (checked in, or by the schedule) who are red
    for p in db.rows(conn, """SELECT id, full_name FROM people WHERE active = 1 AND (status = 'on_shift'
                              OR id IN (SELECT a.person_id FROM shift_assignments a JOIN shifts s ON s.id = a.shift_id
                              WHERE a.status = 'assigned' AND s.starts_at <= ? AND s.ends_at > ?))""",
                     (db.ts(now), db.ts(now))):
        f = fatigue(conn, p["id"], now)
        if f["level"] != "red":
            continue
        cur_id = current_shift(conn, p["id"], now)
        if cur_id and (cur_id, p["id"]) in seen:
            continue
        repl = None
        shift_end = db.scalar(conn, "SELECT ends_at FROM shifts WHERE id = ?", (cur_id,)) if cur_id else None
        if shift_end and db.parse_ts(shift_end) > now:  # replacement only for the rest of a running shift
            cands = [c for c in candidates_for_shift(conn, cur_id, limit=5, now=now) if c["eligible"]]
            repl = cands[0] if cands else None
        open_s = _open_session(conn, p["id"])
        issues.append({"kind": "relieve", "person_id": p["id"], "person": p["full_name"], "fatigue": f,
                       "shift_id": cur_id,
                       "project_id": (open_s or {}).get("project_id") or (db.scalar(
                           conn, "SELECT project_id FROM shifts WHERE id = ?", (cur_id,)) if cur_id else None),
                       "replacement": repl})
    return issues


def relieve(conn: sqlite3.Connection, person_id: int, actor: dict, reason: str = "",
            replacement_id: int | None = None, by: str | None = None, check_out_now: bool = True) -> dict:
    """Order someone off duty (fatigue), optionally putting a replacement on their shift.
    AI actors pass check_out_now=False: the person checks out themselves when they actually leave."""
    require_supervisor(actor, actor_lang(actor))
    open_s = _open_session(conn, person_id)
    cur_id = current_shift(conn, person_id)
    result: dict[str, Any] = {}
    if cur_id:
        sh = shift(conn, cur_id)
        still_assigned = any(a["person_id"] == person_id for a in sh["assigned"])
        if replacement_id and still_assigned:
            result = swap(conn, cur_id, person_id, replacement_id, actor, reason, by=by)
        elif replacement_id:
            assign(conn, cur_id, replacement_id, actor, by=by, reason=reason)
        elif still_assigned:      # off duty without a replacement: the shift is now short (autopilot refills it)
            with db.tx(conn):
                _keep_worked_part(conn, cur_id, person_id, db.utcnow())
                conn.execute("UPDATE shift_assignments SET status = 'cancelled' WHERE shift_id = ? AND person_id = ? "
                             "AND status = 'assigned'", (cur_id, person_id))
    if open_s and check_out_now:
        check_out(conn, person_id, actor, reason=reason)
    name = db.scalar(conn, "SELECT full_name FROM people WHERE id = ?", (person_id,))
    log_id = logbook.add(conn, "people", t("log_relieved", "pl", name=name, reason=reason or "-"),
                         project_id=(open_s or {}).get("project_id") or (db.scalar(
                             conn, "SELECT project_id FROM shifts WHERE id = ?", (cur_id,)) if cur_id else None),
                         actor_id=actor.get("id"),
                         actor_label=actor.get("full_name"))
    notify.send(conn, [person_id], "n_relieved", level="warning", log_id=log_id, reason=reason or "-")
    result["log_id"] = log_id
    return result
