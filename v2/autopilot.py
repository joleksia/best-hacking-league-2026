"""The autopilot: one cycle of the model-free branch of the decision tree (docs/TREE.md 7.2), every
autopilot_every_min minutes. Each step acts once on the state as it is now, so a cycle after hours of downtime does
not replay missed cycles.

    1. fatigue      each person on duty: warn at fatigue_warn; at fatigue_release replace, release, or (nobody
                    left) crisis rotation that keeps crisis_min_share of the task
    2. rotation     ongoing tasks: hand over before rotation_h when a qualified replacement is free
    3. time frames  check cards at expected_end; no answer after task_grace_min: job -> overdue, ongoing ->
                    auto-extend by its estimate (again at the next end), taper -> release one person every
                    taper_step_min until nobody is left, then close it as "wound down, not confirmed"
    4. exhausted    an incident where exhausted_share of the people on duty are tired and nobody is free
    5. completion   one grouped "complete missing information" item per incident every completion_every_h

Actions go through approvals.act_or_propose, so the autonomy mode decides whether they run or wait.
"""
from __future__ import annotations

import json
import math
import random
import sqlite3
from datetime import timedelta

from . import approvals, clock, db, recipes, rules
from .tools import info, tasks
from .tools.base import log, row, rows

def _tx(conn: sqlite3.Connection):
    return db.tx(conn)


def run_cycle(conn: sqlite3.Connection, rng: random.Random | None = None) -> list[str]:
    """Run one cycle; returns a human-readable list of what happened (also logged)."""
    rng = rng or random.Random()
    report: list[str] = []
    for step in (_fatigue, _rotation, _time_frames, _exhausted, _completion):
        report += step(conn, rng)
    with _tx(conn):
        conn.execute("INSERT INTO settings(key, value) VALUES ('state:autopilot_last', ?) ON CONFLICT(key) "
                     "DO UPDATE SET value = excluded.value", (clock.iso(clock.now()),))
        if report:
            log(conn, None, "autopilot", f"Autopilot cycle: {len(report)} step(s)", data={"report": report})
    return report


def _on_task(conn: sqlite3.Connection) -> list[dict]:
    return rows(conn, "SELECT a.person_id, a.task_id, a.assigned_at, p.name, t.title, t.incident_id, t.headcount "
                      "FROM assignments a JOIN people p ON p.id = a.person_id JOIN tasks t ON t.id = a.task_id "
                      "WHERE a.ended_at IS NULL AND t.status != 'done' ORDER BY a.task_id, a.id")


# ---------------------------------------------------------------- 1. fatigue
def _fatigue(conn: sqlite3.Connection, rng: random.Random) -> list[str]:
    out: list[str] = []
    warn, release_at = db.rule(conn, "fatigue_warn"), db.rule(conn, "fatigue_release")
    by_task: dict[int, list[dict]] = {}
    for a in _on_task(conn):
        a["fatigue"] = rules.fatigue(conn, a["person_id"])
        by_task.setdefault(a["task_id"], []).append(a)
    for task_id, team in by_task.items():
        task = row(conn, "SELECT * FROM tasks WHERE id = ?", (task_id,))
        tired = [a for a in team if a["fatigue"]["pct"] >= release_at]
        for a in team:
            if warn <= a["fatigue"]["pct"] < release_at:
                with _tx(conn):
                    r = info.alert_raise(conn, None, "warning", f"{a['name']} is at {a['fatigue']['pct']} % fatigue "
                                         f"on {a['title']}.", a["incident_id"], key=f"warn:{a['person_id']}")
                if not r["repeated"]:
                    out.append(f"warned about {a['name']} ({a['fatigue']['pct']} %)")
        if not tired:
            continue
        crisis_key = f"crisis:{task_id}"
        in_crisis = row(conn, "SELECT created_at FROM alerts WHERE key = ? AND closed_at IS NULL", (crisis_key,))
        tired.sort(key=lambda a: -a["fatigue"]["hours_24h"])
        keep_n = max(1, math.ceil(db.rule(conn, "crisis_min_share") * task["headcount"]))
        fresh_left = len(team) - len(tired)
        still_tired = []
        for a in tired:                                              # replace whoever can be replaced
            if recipes.candidates(conn, task, {a["person_id"]})["eligible"]:
                r = approvals.act_or_propose(conn, "replace", {"person_out": a["person_id"], "task_id": task_id},
                                             f"Replace {a['name']} on {task['title']} ({a['fatigue']['pct']} % fatigue)",
                                             incident_id=task["incident_id"])
                out.append(_say(r, f"replaced {a['name']} on {task['title']}"))
            else:
                still_tired.append(a)
        if not still_tired:
            continue
        need_keep = max(0, keep_n - fresh_left)
        keep = set(recipes.crisis_keep(conn, task, still_tired, rng)[:need_keep]) if need_keep else set()
        for a in still_tired:
            if a["person_id"] in keep:
                continue
            r = approvals.act_or_propose(conn, "release", {"person_ids": [a["person_id"]]},
                                         f"Release {a['name']} from {task['title']} ({a['fatigue']['pct']} % fatigue)",
                                         incident_id=task["incident_id"])
            out.append(_say(r, f"released {a['name']} ({a['fatigue']['pct']} %)"))
        if keep:
            names = ", ".join(a["name"] for a in still_tired if a["person_id"] in keep)
            with _tx(conn):
                r = info.alert_raise(conn, None, "critical", f"No staff for {task['title']}: crisis rotation, "
                                     f"{names} stay(s) on duty although exhausted. "
                                     + (recipes.recruiting_suggestion(conn, task["incident_id"]) or ""),
                                     task["incident_id"], key=crisis_key)
            if not r["repeated"]:
                out.append(f"crisis rotation on {task['title']}: keeping {names}")
            out += _crisis_swap(conn, task, [a for a in still_tired if a["person_id"] in keep], in_crisis)
    return out


def _crisis_swap(conn: sqlite3.Connection, task: dict, kept: list[dict], in_crisis: dict | None) -> list[str]:
    """Every crisis_rotation_h, swap a kept person with someone whose rest is over (fallback list, least worked).
    The fallback person is over assign_max by definition, so the swap is forced: TREE 7.2 accepts that in a crisis."""
    out: list[str] = []
    every = timedelta(hours=db.rule(conn, "crisis_rotation_h"))
    now = clock.now()
    for a in kept:
        if clock.parse(a["assigned_at"]) > now - every:
            continue
        fb = recipes.candidates(conn, task, {a["person_id"]})["fallback"]
        if not fb or fb[0]["fatigue"]["hours_24h"] >= a["fatigue"]["hours_24h"]:
            continue
        r = approvals.act_or_propose(conn, "replace", {"person_out": a["person_id"], "task_id": task["id"],
                                                       "person_in": fb[0]["id"], "force": True},
                                     f"Crisis rotation on {task['title']}: {fb[0]['name']} takes over from {a['name']}",
                                     incident_id=task["incident_id"])
        out.append(_say(r, f"crisis rotation: {fb[0]['name']} took over from {a['name']}"))
    return out


# ---------------------------------------------------------------- 2. rotation on ongoing tasks
def _rotation(conn: sqlite3.Connection, rng: random.Random) -> list[str]:
    out: list[str] = []
    now = clock.now()
    soon = timedelta(minutes=db.rule(conn, "autopilot_every_min"))
    for a in _on_task(conn):
        task = row(conn, "SELECT * FROM tasks WHERE id = ?", (a["task_id"],))
        if task["type"] != "ongoing":
            continue
        if clock.parse(a["assigned_at"]) + timedelta(hours=tasks.rotation_h(conn, task)) > now + soon:
            continue
        if not recipes.candidates(conn, task, {a["person_id"]})["eligible"]:
            continue                       # nobody qualified is free: shift mode, the fatigue step takes over
        r = approvals.act_or_propose(conn, "replace", {"person_out": a["person_id"], "task_id": task["id"]},
                                     f"Rotation on {task['title']}: hand over from {a['name']}",
                                     incident_id=task["incident_id"])
        out.append(_say(r, f"rotation on {task['title']}: {a['name']} handed over"))
    return out


# ---------------------------------------------------------------- 3. task time frames
def _time_frames(conn: sqlite3.Connection, rng: random.Random) -> list[str]:
    out: list[str] = []
    now = clock.now()
    grace = timedelta(minutes=db.rule(conn, "task_grace_min"))
    for t in rows(conn, "SELECT * FROM tasks WHERE status != 'done' AND expected_end IS NOT NULL "
                        "AND expected_end <= ?", (clock.iso(now),)):
        if t["checked_at"] is None:                       # first time past the estimate: ask the supervisors
            with _tx(conn):
                approvals.propose(conn, "", {}, f"Is '{t['title']}' finished? (estimate {t['estimate_h'] or '?'} h)", kind="task_check", risk="low",
                                  incident_id=t["incident_id"], task_id=t["id"])
                conn.execute("UPDATE tasks SET checked_at = ?, next_action_at = ? WHERE id = ?",
                             (clock.iso(now), clock.iso(now + grace), t["id"]))
            out.append(f"asked whether {t['title']} is finished")
            continue
        if not t["next_action_at"] or clock.parse(t["next_action_at"]) > now:
            continue
        out += _no_answer(conn, t)
    return out


def _no_answer(conn: sqlite3.Connection, t: dict) -> list[str]:
    now = clock.now()
    if t["type"] == "job":
        with _tx(conn):
            tasks.task_set_status(conn, None, t["id"], "overdue", "no answer to the check card")
            conn.execute("UPDATE tasks SET next_action_at = NULL WHERE id = ?", (t["id"],))
            info.alert_raise(conn, None, "warning", f"{t['title']} is overdue and nobody confirmed it finished.",
                             t["incident_id"], key=f"overdue:{t['id']}")
        return [f"{t['title']} is overdue"]
    if t["type"] == "ongoing":
        hours = t["estimate_h"] or tasks.rotation_h(conn, t)
        if not approvals.may_run_alone(conn, "low"):
            return []
        with _tx(conn):
            tasks.task_extend(conn, None, t["id"], hours, confirmed=False)
            conn.execute("UPDATE tasks SET next_action_at = NULL WHERE id = ?", (t["id"],))
            conn.execute("UPDATE approvals SET status = 'expired' WHERE task_id = ? AND status = 'pending'", (t["id"],))
        return [f"{t['title']} auto-extended by {hours:g} h"]
    # taper: release one person, most fatigued first, until nobody is left
    team = tasks.assigned(conn, t["id"])
    if not team:
        with _tx(conn):
            tasks.task_set_status(conn, None, t["id"], "done", "wound down, not confirmed")
            conn.execute("UPDATE approvals SET status = 'expired' WHERE task_id = ? AND status = 'pending'", (t["id"],))
        return [f"{t['title']} wound down and closed (not confirmed)"]
    worst = max(team, key=lambda a: rules.fatigue(conn, a["person_id"])["pct"])
    r = approvals.act_or_propose(conn, "release", {"person_ids": [worst["person_id"]], "replace": False},
                                 f"Wind down {t['title']}: release {worst['name']}", incident_id=t["incident_id"])
    with _tx(conn):
        conn.execute("UPDATE tasks SET next_action_at = ? WHERE id = ?",
                     (clock.iso(now + timedelta(minutes=db.rule(conn, "taper_step_min"))), t["id"]))
    return [_say(r, f"wind-down of {t['title']}: released {worst['name']}")]


# ---------------------------------------------------------------- 4. staff exhausted
def _exhausted(conn: sqlite3.Connection, rng: random.Random) -> list[str]:
    out: list[str] = []
    warn, share = db.rule(conn, "fatigue_warn"), db.rule(conn, "exhausted_share")
    for inc in rows(conn, "SELECT * FROM incidents WHERE status = 'active'"):
        team = [a for a in _on_task(conn) if a["incident_id"] == inc["id"]]
        key = f"exhausted:{inc['id']}"
        if not team:
            continue
        tired = sum(1 for a in team if rules.fatigue(conn, a["person_id"])["pct"] >= warn)
        open_tasks = rows(conn, "SELECT * FROM tasks WHERE incident_id = ? AND status != 'done'", (inc["id"],))
        nobody_free = not any(recipes.candidates(conn, t)["eligible"] for t in open_tasks)
        with _tx(conn):
            if tired / len(team) >= share and nobody_free:
                hint = recipes.recruiting_suggestion(conn, inc["id"]) or "Call more volunteers."
                r = info.alert_raise(conn, None, "critical", f"Staff exhausted in {inc['name']}: {tired} of "
                                     f"{len(team)} people are tired and nobody is free. {hint}", inc["id"], key=key)
                if not r["repeated"]:
                    out.append(f"staff exhausted in {inc['name']}")
            else:
                info.alert_close(conn, None, key=key)
    return out


# ---------------------------------------------------------------- 5. completion list
def _completion(conn: sqlite3.Connection, rng: random.Random) -> list[str]:
    out: list[str] = []
    now = clock.now()
    every = timedelta(hours=db.rule(conn, "completion_every_h"))
    last = row(conn, "SELECT value FROM settings WHERE key = 'state:completion_last'")
    if last and clock.parse(last["value"]) > now - every:
        return out
    with _tx(conn):
        conn.execute("INSERT INTO settings(key, value) VALUES ('state:completion_last', ?) ON CONFLICT(key) "
                     "DO UPDATE SET value = excluded.value", (clock.iso(now),))
        groups: dict = {}
        for m in rows(conn, "SELECT * FROM missing_info WHERE filled_at IS NULL ORDER BY subject, field"):
            groups.setdefault(m["incident_id"], {}).setdefault(m["subject"], []).append(m["field"])
        for iid, subjects in groups.items():
            conn.execute("UPDATE approvals SET status = 'expired' WHERE kind = 'completion' AND status = 'pending' "
                         "AND incident_id IS ?", (iid,))
            lines = [f"{_label(conn, s)}: {', '.join(f)}" for s, f in subjects.items()]
            approvals.propose(conn, "", {"items": lines}, f"Complete missing information ({len(lines)} records)", kind="completion", incident_id=iid)
            out.append(f"grouped {len(lines)} records with missing information")
    return out


def _label(conn: sqlite3.Connection, subject: str) -> str:
    kind, _, id_ = subject.partition(":")
    table = {"person": "people", "item": "items", "place": "places"}.get(kind)
    r = row(conn, f"SELECT name FROM {table} WHERE id = ?", (int(id_),)) if table else None
    return f"{kind} {r['name']}" if r else subject


def _say(r: dict, what: str) -> str:
    if r.get("ran"):
        return what
    if r.get("queued"):
        return f"waiting for approval: {what}"
    return f"could not do it ({r.get('error', '?')}): {what}"
