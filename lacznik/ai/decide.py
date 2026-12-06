"""Decision models: who does it, how much, from where. Deterministic, explainable, offline.

A language model is good at reading a message and bad at reliably choosing among 40 volunteers
under fatigue law. So the choices are made here, by code, the same way every time:

1. hard constraints filter (skill valid at the end of the shift, no overlap, max hours in 24 h,
   max continuous hours, minimum rest, fatigue below red, availability, later shifts stay legal);
2. a weighted score ranks whoever is left (multi-criteria decision analysis):
       score = 40·skill/3 + 30·(1 − fatigue_at_start/100) + 15·(1 − hours_7d/40) + 10·language + 5·team
3. when several places are filled at once, the Hungarian algorithm finds the assignment with the
   best total score (a greedy pick can take the only interpreter for the first shift and leave
   the second shift impossible to fill);
4. supplies: quantity = what the site needs for the next 24 h (burn rate from occupancy or the last
   24 h, whichever is higher), from the warehouse with the most available stock; scarce stock goes
   by priority, share of vulnerable people and deadline (inventory.allocation_plan).

Every function returns the choice and the reason a human can read, including why the others
were not chosen.
"""
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from .. import config, db
from ..i18n import t
from ..services import fatigue as fat
from ..services import inventory as inv
from ..services import projects as prj

BIG = 10 ** 6
WEIGHTS = {"skill": 40, "rest": 30, "load": 15, "language": 10, "team": 5}


@dataclass
class Choice:
    value: Any
    label: str
    why: str                                   # one line for the answer and the proposal's reason
    model: str                                 # ranking | hungarian | decision_tree | forecast | lookup
    alternatives: list[dict] = field(default_factory=list)
    excluded: list[dict] = field(default_factory=list)

    def brief(self) -> dict:
        return {"value": self.value, "label": self.label, "why": self.why, "model": self.model,
                "alternatives": self.alternatives[:4], "excluded": self.excluded[:6]}


class NoChoice(Exception):
    """Nobody / nothing satisfies the constraints. The message says why."""


# ---------------------------------------------------------------- Hungarian algorithm (min-cost assignment)
def hungarian(cost: list[list[float]]) -> list[int]:
    """Optimal assignment for a rectangular cost matrix (rows ≤ columns after padding).
    Returns for each row the chosen column. O(n³), pure Python (no SciPy needed offline)."""
    n_rows = len(cost)
    if not n_rows:
        return []
    n_cols = max(len(r) for r in cost)
    n = max(n_rows, n_cols)
    a = [[0.0] * (n + 1) for _ in range(n + 1)]
    for i in range(n):
        for j in range(n):
            a[i + 1][j + 1] = cost[i][j] if i < n_rows and j < len(cost[i]) else 0.0
    u, v, p, way = [0.0] * (n + 1), [0.0] * (n + 1), [0] * (n + 1), [0] * (n + 1)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [math.inf] * (n + 1)
        used = [False] * (n + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], math.inf, 0
            for j in range(1, n + 1):
                if not used[j]:
                    cur = a[i0][j] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(n + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    res = [-1] * n_rows
    for j in range(1, n + 1):
        if p[j] and p[j] <= n_rows and j <= n_cols:
            res[p[j] - 1] = j - 1
    return res


# ---------------------------------------------------------------- explanations
def _vlist(codes: list[str], lang: str) -> str:
    return ", ".join(t("v_" + c, lang) for c in codes)


def _cand_why(c: dict, lang: str, language: str | None = None) -> str:
    f = (c.get("at_start") or {}).get("score", c.get("fatigue"))
    langs = f", {language}" if language and language in (c.get("languages") or "").split(",") else ""
    return t("dm_pick", lang, name=c["name"], score=c["score"], lvl=c.get("skill_level", 0),
             f=f if f is not None else "?", extra=langs)


def _excluded(ranked: list[dict], lang: str, n: int = 4) -> list[dict]:
    return [{"name": c["name"], "why": _vlist(c["violations"], lang)} for c in ranked if not c["eligible"]][:n]


def _why_nobody(ranked: list[dict], lang: str) -> str:
    counts: dict[str, int] = {}
    for c in ranked:
        for v in c["violations"]:
            counts[v] = counts.get(v, 0) + 1
    top = ", ".join(f"{t('v_' + k, lang)}: {n}" for k, n in sorted(counts.items(), key=lambda x: -x[1])[:3])
    return t("dm_nobody", lang, why=top or "—")


# ---------------------------------------------------------------- people
def best_for_shift(conn: sqlite3.Connection, shift_id: int, lang: str, exclude: set[int] | None = None) -> Choice:
    sh = fat.shift(conn, shift_id)
    if not sh:
        raise NoChoice(f"shift {shift_id} does not exist")
    ranked = [c for c in fat.candidates_for_shift(conn, shift_id, limit=300) if c["person_id"] not in (exclude or set())]
    ok = [c for c in ranked if c["eligible"]]
    if not ok:
        raise NoChoice(_why_nobody(ranked, lang))
    c = ok[0]
    return Choice(c["person_id"], c["name"], _cand_why(c, lang, sh.get("language")), "ranking",
                  alternatives=[{"name": x["name"], "score": x["score"]} for x in ok[1:4]],
                  excluded=_excluded(ranked, lang))


def best_for_task(conn: sqlite3.Connection, task_id: int, lang: str) -> Choice:
    x = prj.task(conn, task_id)
    if not x:
        raise NoChoice(f"task {task_id} does not exist")
    ranked = prj.candidates_for_task(conn, task_id, limit=300)
    ok = [c for c in ranked if c["eligible"] and c["person_id"] != x["assignee_id"]]
    if not ok:
        raise NoChoice(_why_nobody(ranked, lang))
    c = ok[0]
    return Choice(c["person_id"], c["name"], _cand_why(c, lang, x.get("language")) +
                  t("dm_open_tasks", lang, n=c["open_tasks"]), "ranking",
                  alternatives=[{"name": y["name"], "score": y["score"]} for y in ok[1:4]],
                  excluded=_excluded(ranked, lang))


def shift_of(conn: sqlite3.Connection, person_id: int, lang: str) -> Choice:
    """The shift someone is on now, else their next one (for "replace Anna", "take Anna off her shift")."""
    cur = fat.current_shift(conn, person_id)
    row = db.row(conn, "SELECT id, title, starts_at FROM shifts WHERE id = ?", (cur,)) if cur else None
    if not row:
        row = db.row(conn, """SELECT s.id, s.title, s.starts_at FROM shift_assignments a JOIN shifts s ON s.id = a.shift_id
                              WHERE a.person_id = ? AND a.status = 'assigned' AND s.ends_at > ?
                              ORDER BY s.starts_at LIMIT 1""", (person_id, db.ts()))
    if not row:
        raise NoChoice(t("dm_no_shift", lang))
    return Choice(row["id"], row["title"], t("dm_shift_of", lang, shift=row["title"]), "lookup")


def fill_shifts(conn: sqlite3.Connection, shift_ids: list[int], lang: str) -> tuple[list[dict], list[dict]]:
    """Fill the missing places of several shifts at once with the best total score (Hungarian).
    Returns (assignments [{shift_id, person_id, why}], shortfalls [{shift_id, title, missing, why}])."""
    slots: list[dict] = []
    ranked_by_shift: dict[int, list[dict]] = {}
    for sid in shift_ids:
        sh = fat.shift(conn, sid)
        if not sh:
            continue
        missing = sh["headcount"] - len(sh["assigned"])
        if missing <= 0:
            continue
        ranked = fat.candidates_for_shift(conn, sid, limit=300)
        ranked_by_shift[sid] = ranked
        slots += [{"shift": sh, "ranked": ranked}] * missing
    if not slots:
        return [], []
    people = sorted({c["person_id"] for s in slots for c in s["ranked"] if c["eligible"]})
    col = {p: j for j, p in enumerate(people)}
    cost = []
    for s in slots:
        row = [float(BIG)] * max(len(people), 1)
        for c in s["ranked"]:
            if c["eligible"] and c["person_id"] in col:
                row[col[c["person_id"]]] = 100.0 - c["score"]
        cost.append(row)
    pick = hungarian(cost) if people else [-1] * len(slots)
    out, filled = [], {}
    for i, (s, j) in enumerate(zip(slots, pick)):
        sid = s["shift"]["id"]
        if j < 0 or j >= len(people) or cost[i][j] >= BIG:
            continue          # no eligible person left for this place
        c = next((c for c in s["ranked"] if c["person_id"] == people[j]), None)
        if not c or not c["eligible"]:
            continue
        out.append({"shift_id": sid, "person_id": c["person_id"], "name": c["name"], "score": c["score"],
                    "why": _cand_why(c, lang, s["shift"].get("language")) + " · " + t("dm_hungarian", lang)})
        filled[sid] = filled.get(sid, 0) + 1
    shortfalls = []
    for sid, ranked in ranked_by_shift.items():
        sh = next(s["shift"] for s in slots if s["shift"]["id"] == sid)
        short = sh["headcount"] - len(sh["assigned"]) - filled.get(sid, 0)
        if short > 0:
            shortfalls.append({"shift_id": sid, "title": sh["title"], "missing": short, "starts_at": sh["starts_at"],
                               "why": _why_nobody(ranked, lang)})
    return out, shortfalls


def short_shifts(conn: sqlite3.Connection, project_id: int | None) -> list[int]:
    now = db.utcnow()
    return [r["id"] for r in db.rows(conn, """SELECT s.id FROM shifts s WHERE (? IS NULL OR s.project_id = ?)
                                              AND s.ends_at > ? AND s.starts_at < ? AND s.headcount >
                                              (SELECT COUNT(*) FROM shift_assignments a WHERE a.shift_id = s.id
                                               AND a.status = 'assigned') ORDER BY s.starts_at""",
                                     (project_id, project_id, db.ts(now),
                                      db.ts(now + timedelta(hours=config.SHIFT_LOOKAHEAD_H))))]


# ---------------------------------------------------------------- supplies
def supply_need(conn: sqlite3.Connection, item_id: int, site_id: int, lang: str) -> Choice:
    fc = next((f for f in inv.forecast_site(conn, site_id) if f["item_id"] == item_id), None)
    unit = db.scalar(conn, "SELECT unit FROM items WHERE id = ?", (item_id,)) or ""
    if not fc or fc["need_for_24h"] <= 0:
        raise NoChoice(t("dm_no_need", lang))
    qty = float(math.ceil(fc["need_for_24h"]))
    return Choice(qty, f"{qty:g} {unit}", t("dm_qty", lang, qty=f"{qty:g}", unit=unit, h=fc["hours_left"]), "forecast")


def best_warehouse(conn: sqlite3.Connection, item_id: int, qty: float | None, lang: str) -> Choice:
    unit = db.scalar(conn, "SELECT unit FROM items WHERE id = ?", (item_id,)) or ""
    opts = sorted(((w, inv.available(conn, item_id, "warehouse", w["id"])) for w in inv.warehouses(conn)),
                  key=lambda x: -x[1])
    if not opts or opts[0][1] <= 0:
        raise NoChoice(t("dm_no_stock", lang))
    enough = [o for o in opts if qty is None or o[1] + 1e-9 >= qty]
    w, avail = (enough or opts)[0]
    return Choice(w["id"], w["name"], t("dm_warehouse", lang, wh=w["name"], avail=f"{avail:g}", unit=unit), "lookup",
                  alternatives=[{"name": o[0]["name"], "available": o[1]} for o in opts[1:3]])


def supply_priority(conn: sqlite3.Connection, item_id: int, site_id: int) -> int:
    fc = next((f for f in inv.forecast_site(conn, site_id) if f["item_id"] == item_id), None)
    return 5 if fc and fc["status"] == "critical" else 4 if fc and fc["status"] == "low" else 3


# ---------------------------------------------------------------- priorities between positions
# How critical a position is, from the skill it needs (1-5). A transparent table a supervisor can argue with.
SKILL_CRITICALITY = {"first_aid": 5, "psych": 4, "interpreter_uk": 4, "generator": 4, "radio": 3, "driving_c": 3,
                     "driving_b": 3, "cooking": 3, "sandbags": 3, "digging": 3, "registration": 2}
MOVE_MARGIN = 4      # move someone only to a clearly more important position


def shift_priority(conn: sqlite3.Connection, sh: dict, lang: str) -> tuple[int, str]:
    """priority = 4·criticality of the skill + vulnerable people at the site / 5 (max 10) + 4 if it runs now
    (2 if it starts within 2 h). Returns (priority, the explanation)."""
    crit = SKILL_CRITICALITY.get(sh.get("skill_code") or "", 2)
    vul = (db.scalar(conn, "SELECT vulnerable FROM sites WHERE id = ?", (sh["site_id"],)) or 0) if sh.get("site_id") else 0
    now = db.utcnow()
    start, end = db.parse_ts(sh["starts_at"]), db.parse_ts(sh["ends_at"])
    timing = 4 if start <= now < end else 2 if start - now <= timedelta(hours=2) else 0
    p = 4 * crit + min(10, vul // 5) + timing
    when = t("dm_prio_now", lang) if timing == 4 else t("dm_prio_soon", lang) if timing == 2 else ""
    return p, t("dm_prio", lang, p=p, skill=sh.get("skill_name") or "—", crit=crit, vul=vul) + (f", {when}" if when else "")


def move_candidate(conn: sqlite3.Connection, target: dict, lang: str, exclude: set[int]) -> dict | None:
    """Nobody free and eligible for `target`: the best person whose ONLY obstacle is another assignment at the
    same time, in the same incident, on a clearly less important position. Returns {person_id, name, from_shift,
    why} or None. Their move is two steps (leave the other shift, then take this one), each checked again."""
    p_target, why_target = shift_priority(conn, target, lang)
    best = None
    for c in fat.candidates_for_shift(conn, target["id"], limit=300):
        if c["person_id"] in exclude or c["violations"] != ["overlap"]:
            continue
        other = db.row(conn, """SELECT s.id FROM shift_assignments a JOIN shifts s ON s.id = a.shift_id
                                WHERE a.person_id = ? AND a.status = 'assigned' AND s.id != ? AND s.project_id = ?
                                AND s.starts_at < ? AND s.ends_at > ?""",
                       (c["person_id"], target["id"], target["project_id"], target["ends_at"], target["starts_at"]))
        if not other:
            continue
        src = fat.shift(conn, other["id"])
        p_src, why_src = shift_priority(conn, src, lang)
        if p_target - p_src < MOVE_MARGIN:
            continue
        gain = (p_target - p_src, c["score"])
        if best is None or gain > best["gain"]:
            best = {"person_id": c["person_id"], "name": c["name"], "from_shift": src["id"], "from_title": src["title"],
                    "gain": gain, "why": t("dm_move", lang, name=c["name"], to=target["title"], why_to=why_target,
                                           frm=src["title"], why_from=why_src)}
    return best

