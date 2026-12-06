"""Follow-ups: what the assistant asks after a supervisor's own command.

"Release Anna" is the supervisor's decision, so it runs at once. It leaves a gap; who fills it is the AI's
choice, so that part is asked, with the reason:

- every shift the command freed (the person was on it before and is not now) gets the best FREE eligible
  volunteer (constraints → score), or, if nobody is free, the best person whose only obstacle is a clearly less
  important position at the same time in the same incident (priority = skill criticality, vulnerable people,
  running now): "move Jan from sorting (priority 10) to the medical night shift (priority 26)?";
- open tasks of someone who is no longer available get the best eligible person (task priority shown);
- nothing to suggest → the answer says why (e.g. nobody meets the limits).

Suggestions are proposals with origin "suggestion": they always wait for a yes (button, or "tak" in the chat).
"""
from __future__ import annotations

import sqlite3

from .. import db
from ..i18n import t
from ..services import fatigue as fat
from ..services import projects as prj
from . import decide

FREES_SHIFTS = {"relieve_person", "unassign_shift", "record_attendance", "update_person"}
FREES_TASKS = {"relieve_person", "record_attendance", "update_person"}


def people_of(p: dict) -> set[int]:
    """People a step takes away from their work (only steps that can leave a gap)."""
    a = p["args_obj"]
    if p["tool"] not in FREES_SHIFTS or not a.get("person_id") or isinstance(a.get("person_id"), dict):
        return set()
    if p["tool"] == "record_attendance" and a.get("action") == "check_in":
        return set()
    if p["tool"] == "update_person" and not (a.get("status") in ("unavailable", "off") or a.get("active") is False):
        return set()
    if p["tool"] == "relieve_person" and a.get("replacement_person_id"):
        return set()
    return {int(a["person_id"])}


def snapshot(conn: sqlite3.Connection, person_ids: set[int]) -> dict[int, set[int]]:
    """Shifts (not yet over) each person is assigned to now."""
    out = {}
    for pid in person_ids:
        out[pid] = {r["shift_id"] for r in db.rows(conn, """SELECT a.shift_id FROM shift_assignments a JOIN shifts s
                                                           ON s.id = a.shift_id WHERE a.person_id = ? AND
                                                           a.status = 'assigned' AND s.ends_at > ?""", (pid, db.ts()))}
    return out


def suggest(conn: sqlite3.Connection, executed: list[dict], before: dict[int, set[int]], lang: str) -> tuple[list[dict], list[str]]:
    """(steps [{tool, args, why, after: index | None}], notes) for what the executed commands left open."""
    steps: list[dict] = []
    notes: list[str] = []
    after_now = snapshot(conn, set(before))
    used: set[int] = set()
    for p in executed:
        for pid in people_of(p):
            name = db.scalar(conn, "SELECT full_name FROM people WHERE id = ?", (pid,)) or f"#{pid}"
            for sid in sorted(before.get(pid, set()) - after_now.get(pid, set())):
                sh = fat.shift(conn, sid)
                if not sh or len(sh["assigned"]) >= sh["headcount"]:
                    continue
                prio, prio_why = decide.shift_priority(conn, sh, lang)
                try:
                    ch = decide.best_for_shift(conn, sid, lang, exclude=used | {pid})
                    used.add(ch.value)
                    why = t("fu_fill", lang, shift=sh["title"], name=name) + " " + ch.why + " · " + prio_why
                    steps.append({"tool": "assign_shift", "args": {"shift_id": sid, "person_id": ch.value,
                                                                   "reason": why[:500]}, "why": why, "after": None})
                    continue
                except decide.NoChoice as e:
                    nobody = str(e)
                mv = decide.move_candidate(conn, sh, lang, used | {pid})
                if mv:
                    used.add(mv["person_id"])
                    steps.append({"tool": "unassign_shift", "args": {"shift_id": mv["from_shift"], "person_id": mv["person_id"],
                                                                     "reason": mv["why"][:500]}, "why": mv["why"], "after": None})
                    steps.append({"tool": "assign_shift", "args": {"shift_id": sid, "person_id": mv["person_id"],
                                                                   "reason": mv["why"][:500]},
                                  "why": mv["why"], "after": len(steps) - 1})
                else:
                    notes.append(t("fu_no_one", lang, shift=sh["title"], p=prio) + " " + nobody)
            if p["tool"] in FREES_TASKS:
                for x in prj.tasks(conn, assignee_id=pid, open_only=True):
                    if x["status"] not in ("assigned", "in_progress"):
                        continue
                    try:
                        ch = decide.best_for_task(conn, x["id"], lang)
                    except decide.NoChoice as e:
                        notes.append(t("fu_task_no_one", lang, title=x["title"], p=x["priority"]) + " " + str(e))
                        continue
                    why = t("fu_task", lang, title=x["title"], p=x["priority"], name=name) + " " + ch.why
                    steps.append({"tool": "assign_task", "args": {"task_id": x["id"], "person_id": ch.value,
                                                                  "reason": why[:500]}, "why": why, "after": None})
    return steps, notes
