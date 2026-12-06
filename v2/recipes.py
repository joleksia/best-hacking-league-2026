"""Recipes: the goals the assistant and the UI call. Each one runs atomic tools in the order docs/TREE.md section 3
fixes, inside one transaction, and returns what it did plus warnings and suggestions for the supervisor.

A recipe never decides whether it may run: autonomy and approvals (TREE rule 4) are the caller's job. It only knows
when a request is a *big change* (TREE rule 1): then, without force, it raises BigChange with the reason and a safer
alternative, and changes nothing. With force it runs and records the warnings.
"""
from __future__ import annotations

import math
import random
import sqlite3
from dataclasses import dataclass, field

from . import clock, db, rules
from .tools import incidents, info, people, supplies, tasks
from .tools.base import ToolError, log, must, require_supervisor, row, rows, tool


class BigChange(ToolError):
    """The request is a big change (TREE rule 1). Repeat with force to run it anyway."""


@dataclass
class Result:
    done: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)
    data: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"done": self.done, "warnings": self.warnings, "suggestions": self.suggestions, **self.data}


def _run(conn: sqlite3.Connection, fn, *args, **kwargs) -> dict:
    """Run a recipe body in one transaction; a ToolError anywhere rolls everything back."""
    with db.tx(conn):
        res: Result = fn(conn, *args, **kwargs)
    return res.as_dict()


# ---------------------------------------------------------------- shared steps
def candidates(conn: sqlite3.Connection, task: dict, exclude: set[int] | None = None) -> dict:
    """TREE 3.10. {'eligible': [...], 'fallback': [...]} - each a person dict with 'fatigue' and 'why_not'.

    Eligible: active, not on another task, not resting (or rest over), fits skill and language, projected fatigue
    at the task's planned end <= assign_max. Ranked by fewest hours in 24 h, then skill level, then language.
    Fallback: people who fail ONLY on fatigue, fewest hours first (call them when nobody else is left)."""
    exclude = exclude or set()
    now = clock.now()
    until = tasks.plan_until(conn, task)
    limit = db.rule(conn, "assign_max")
    eligible, fallback = [], []
    for p in rows(conn, "SELECT * FROM people WHERE active = 1 AND role = 'volunteer' AND id NOT IN "
                        "(SELECT person_id FROM assignments WHERE ended_at IS NULL)"):
        if p["id"] in exclude:
            continue
        if p["duty"] == "resting" and p["resting_until"] and clock.parse(p["resting_until"]) > now:
            continue
        misfit = tasks.check_fit(conn, task, p)
        if misfit:
            continue
        proj = rules.projected(conn, p["id"], until)
        level = row(conn, "SELECT level FROM person_skills WHERE person_id = ? AND skill = ?",
                    (p["id"], task["skill"] or ""))
        p["fatigue"] = proj
        p["skill_level"] = level["level"] if level else 0
        if proj["pct"] <= limit:
            eligible.append(p)
        else:
            p["why_not"] = f"fatigue would reach {proj['pct']} %"
            fallback.append(p)
    eligible.sort(key=lambda p: (p["fatigue"]["hours_24h"], -p["skill_level"], p["name"]))
    fallback.sort(key=lambda p: (p["fatigue"]["hours_24h"], p["name"]))
    return {"eligible": eligible, "fallback": fallback}


def recruiting_suggestion(conn: sqlite3.Connection, incident_id: int, exclude: set[int] | None = None) -> str | None:
    """TREE 7.3: name the skills most short in the incident (needed by open tasks minus eligible people)."""
    short: dict[str, int] = {}
    for t in rows(conn, "SELECT * FROM tasks WHERE incident_id = ? AND status != 'done'", (incident_id,)):
        missing = t["headcount"] - len(tasks.assigned(conn, t["id"]))
        if missing <= 0:
            continue
        free = len(candidates(conn, t, exclude)["eligible"])
        if missing > free:
            key = t["skill"] or "any skill"
            short[key] = short.get(key, 0) + missing - free
    if not short:
        return None
    parts = ", ".join(f"{n} x {s}" for s, n in sorted(short.items(), key=lambda kv: -kv[1]))
    return f"Recruit more volunteers: {parts}."


def _fallback_hint(c: dict) -> str | None:
    if not c["fallback"]:
        return None
    names = ", ".join(f"{p['name']} ({p['fatigue']['hours_24h']:g} h in 24 h)" for p in c["fallback"][:3])
    return f"Or call in already tired volunteers, least worked first: {names}."


def _staff(conn: sqlite3.Connection, actor: dict | None, task: dict, exclude: set[int], res: Result) -> int | None:
    """Find and put the best eligible replacement on the task. Returns their id, or None (task left short)."""
    c = candidates(conn, task, exclude)
    if c["eligible"]:
        p = c["eligible"][0]
        _ensure_member(conn, actor, task["incident_id"], p["id"])
        if p["duty"] != "on":
            people.person_set_duty(conn, actor, p["id"], "on")
        tasks.assign(conn, actor, task["id"], p["id"])
        res.done.append(f"{p['name']} took over {task['title']}")
        return p["id"]
    tasks.task_set_status(conn, actor, task["id"], "unattended", "nobody available")
    msg = f"Nobody is available for {task['title']}; the task is unattended."
    res.warnings.append(msg)
    info.alert_raise(conn, actor, "warning", msg, task["incident_id"], key=f"unattended:{task['id']}")
    for s in (recruiting_suggestion(conn, task["incident_id"], exclude), _fallback_hint(c)):
        if s and s not in res.suggestions:
            res.suggestions.append(s)
    return None


def _ensure_member(conn: sqlite3.Connection, actor: dict | None, incident_id: int, person_id: int) -> None:
    if not row(conn, "SELECT 1 AS x FROM incident_members WHERE incident_id = ? AND person_id = ?",
               (incident_id, person_id)):
        incidents.incident_add_member(conn, actor, incident_id, person_id)


def _person(conn: sqlite3.Connection, person_id: int) -> dict:
    return must(conn, "people", person_id, "Person")


# ---------------------------------------------------------------- people recipes
def _release(conn, actor, person_id: int, replace: bool, res: Result, exclude: set[int]) -> None:
    p = _person(conn, person_id)
    left = people.active_assignments(conn, person_id)
    for a in left:                                                   # 1. unassign from every task
        tasks.unassign(conn, actor, a["task_id"], person_id, "released")
    if p["duty"] == "on":                                            # 2. off duty, resting min_rest_h
        people.person_set_duty(conn, actor, person_id, "resting")
        res.done.append(f"{p['name']} released" + (f" from {', '.join(a['title'] for a in left)}" if left else ""))
    elif not left:
        res.warnings.append(f"{p['name']} was not on duty.")
    info.alert_close(conn, None, key=f"warn:{person_id}")
    if not replace:
        return
    for a in left:                                                   # 3. replacement for each task left
        t = must(conn, "tasks", a["task_id"], "Task")
        if len(tasks.assigned(conn, t["id"])) < t["headcount"]:
            _staff(conn, actor, t, exclude, res)


@tool("release", kind="recipe", risk="medium")
def release(conn: sqlite3.Connection, actor: dict | None, person_ids: list[int], replace: bool = True,
            force: bool = False) -> dict:
    """Release people from duty: unassign them from every task, set them resting, then find replacements.

    Recipe: -
    Needs: supervisor (a volunteer may release only themself: "end my shift"). Releasing more than
           big_release_share (70 %) of an incident's volunteers at once is a big change and needs force.
    Does: per person: unassign (all tasks) -> resting for min_rest_h -> per task left short: best eligible
          replacement (on duty + assign), or task unattended + alert + recruiting suggestion. Always releases.
    Logs: each atomic step.
    """
    op = actor                          # who the atomic steps run as
    if actor is not None and actor.get("role") != "supervisor":
        if list(person_ids) != [actor["id"]]:
            raise ToolError("Volunteers can end only their own shift.")
        op = None                       # "end my shift": the system carries out the release and the replacement
    def body(conn):
        res = Result()
        if op is None and actor is not None:
            log(conn, actor, "release", f"{actor['name']} ends their shift")
        ids = list(dict.fromkeys(person_ids))
        by_incident: dict[int, set[int]] = {}
        for pid in ids:
            for a in people.active_assignments(conn, pid):
                by_incident.setdefault(a["incident_id"], set()).add(pid)
        share = db.rule(conn, "big_release_share")
        for iid, leaving in by_incident.items():
            working = {r["person_id"] for r in rows(conn, "SELECT a.person_id FROM assignments a JOIN tasks t ON "
                       "t.id = a.task_id WHERE t.incident_id = ? AND a.ended_at IS NULL", (iid,))}
            if len(ids) > 1 and working and len(leaving) / len(working) > share:
                inc = must(conn, "incidents", iid, "Incident")
                msg = (f"This releases {len(leaving)} of {len(working)} people working in {inc['name']} "
                       f"(over {share:.0%}).")
                if not force:
                    raise BigChange(msg + " Release fewer, or repeat with force.")
                res.warnings.append(msg)
        for pid in ids:
            _release(conn, op, pid, replace, res, exclude=set(ids))
        return res
    return _run(conn, body)


@tool("assign_to_task", kind="recipe", risk="low")
def assign_to_task(conn: sqlite3.Connection, actor: dict | None, person_id: int, task_id: int,
                   lead: bool = False, force: bool = False) -> dict:
    """Put a person on a task, setting them on duty first.

    Recipe: -
    Needs: supervisor. Big changes needing force: the person has big_assign_hours (12 h) or more in the last 24 h,
           or lacks the task's skill. Over assign_max (90 %) also needs force (assign's own rule).
    Does: (moves them off their current task if any) -> incident member -> on duty -> assign. Forced assignments
          add warnings and a suggestion to recruit or use less worked volunteers.
    Logs: each atomic step.
    """
    require_supervisor(actor)
    def body(conn):
        res = Result()
        p, t = _person(conn, person_id), must(conn, "tasks", task_id, "Task")
        if any(a["task_id"] == task_id for a in people.active_assignments(conn, person_id)):
            res.warnings.append(f"{p['name']} is already on {t['title']}.")
            return res
        f = rules.fatigue(conn, person_id)
        big = []
        if f["hours_24h"] >= db.rule(conn, "big_assign_hours"):
            big.append(f"{p['name']} has worked {f['hours_24h']:g} h in the last 24 h")
        big += [f"{p['name']} has {r}" for r in tasks.check_fit(conn, t, p) if r.startswith("no skill")]
        if big and not force:
            raise BigChange("; ".join(big) + ". Choose someone else, or repeat with force.")
        for a in people.active_assignments(conn, person_id):
            if a["task_id"] != task_id:
                tasks.unassign(conn, actor, a["task_id"], person_id, f"moved to {t['title']}")
                res.done.append(f"{p['name']} left {a['title']}")
        _ensure_member(conn, actor, t["incident_id"], person_id)
        if p["duty"] != "on":
            res.warnings += people.person_set_duty(conn, actor, person_id, "on", force=force)["warnings"]
        out = tasks.assign(conn, actor, task_id, person_id, lead=lead, force=force)
        res.done.append(f"{p['name']} assigned to {t['title']}")
        res.warnings += out["warnings"] + [w + " (forced)" for w in big]
        if out["warnings"] or big:
            c = candidates(conn, t, {person_id})
            hint = recruiting_suggestion(conn, t["incident_id"]) or "Recruit volunteers with the needed skills."
            res.suggestions.append(hint)
            if c["eligible"]:
                res.suggestions.append(f"Less tired and qualified: {', '.join(x['name'] for x in c['eligible'][:3])}.")
        return res
    return _run(conn, body)


@tool("replace", kind="recipe", risk="medium")
def replace(conn: sqlite3.Connection, actor: dict | None, person_out: int, task_id: int | None = None,
            person_in: int | None = None, force: bool = False) -> dict:
    """Replace a person on a task, with a named person or the best eligible one.

    Recipe: -
    Needs: supervisor; person_out is on a task (on several: task_id says which).
    Does: named person_in -> assign_to_task rules (big change checks, force) -> unassign person_out -> person_in
          on duty + assign -> person_out resting if no other task. Not named and nobody eligible -> person_out is
          released anyway, the task is unattended, with an alert and suggestions (TREE 3.2, Q9).
    Logs: each atomic step.
    """
    require_supervisor(actor)
    def body(conn):
        res = Result()
        out_p = _person(conn, person_out)
        current = people.active_assignments(conn, person_out)
        if task_id is None and len(current) > 1:
            raise ToolError(f"{out_p['name']} is on several tasks: {', '.join(a['title'] for a in current)}. "
                            f"Which one?")
        a = next((x for x in current if task_id is None or x["task_id"] == task_id), None)
        if a is None:
            raise ToolError(f"{out_p['name']} is not on that task.")
        t = must(conn, "tasks", a["task_id"], "Task")
        tasks.unassign(conn, actor, t["id"], person_out, "replaced")
        if person_in is not None:
            in_p = _person(conn, person_in)
            f = rules.fatigue(conn, person_in)
            big = []
            if f["hours_24h"] >= db.rule(conn, "big_assign_hours"):
                big.append(f"{in_p['name']} has worked {f['hours_24h']:g} h in the last 24 h")
            big += [f"{in_p['name']} has {r}" for r in tasks.check_fit(conn, t, in_p) if r.startswith("no skill")]
            if big and not force:
                raise BigChange("; ".join(big) + ". Choose someone else, or repeat with force.")
            if people.active_assignments(conn, person_in):
                raise ToolError(f"{in_p['name']} is busy on another task. Release or move them first.")
            _ensure_member(conn, actor, t["incident_id"], person_in)
            if in_p["duty"] != "on":
                res.warnings += people.person_set_duty(conn, actor, person_in, "on", force=force)["warnings"]
            o = tasks.assign(conn, actor, t["id"], person_in, lead=bool(a["is_lead"]), force=force)
            res.done.append(f"{in_p['name']} replaced {out_p['name']} on {t['title']}")
            res.warnings += o["warnings"] + [w + " (forced)" for w in big]
            if o["warnings"] or big:
                res.suggestions.append(recruiting_suggestion(conn, t["incident_id"])
                                       or "Recruit volunteers with the needed skills.")
        else:
            got = _staff(conn, actor, t, {person_out}, res)
            if got:
                res.done[-1] = f"{_person(conn, got)['name']} replaced {out_p['name']} on {t['title']}"
        if not people.active_assignments(conn, person_out) and out_p["duty"] == "on":
            people.person_set_duty(conn, actor, person_out, "resting")
            res.done.append(f"{out_p['name']} is resting")
        return res
    return _run(conn, body)


@tool("onboard_volunteer", kind="recipe", risk="low")
def onboard_volunteer(conn: sqlite3.Connection, actor: dict | None, name: str, phone: str = "",
                      skills: dict[str, int] | None = None, languages: list[str] | None = None,
                      incident_id: int | None = None) -> dict:
    """Add a volunteer with the minimum data; everything else waits on the completion list.

    Recipe: -
    Needs: supervisor; a name.
    Does: person_create -> person_set_skills (if given) -> incident member (if an incident is given).
          The volunteer starts available and off duty.
    Logs: each atomic step.
    """
    def body(conn):
        res = Result()
        out = people.person_create(conn, actor, name, phone, incident_id=incident_id)
        if skills or languages:
            people.person_set_skills(conn, actor, out["person_id"], skills, languages)
        if incident_id:
            incidents.incident_add_member(conn, actor, incident_id, out["person_id"])
        res.done.append(f"{name} added")
        missing = [m for m in out["missing"] if not ((m == "skills" and skills) or (m == "languages" and languages))]
        if missing:
            res.suggestions.append(f"Still missing for {name}: {', '.join(missing)} (on the completion list).")
        res.data["person_id"] = out["person_id"]
        return res
    return _run(conn, body)


# ---------------------------------------------------------------- incidents and tasks
@tool("open_incident", kind="recipe", risk="medium")
def open_incident(conn: sqlite3.Connection, actor: dict | None, name: str, type: str = "other",
                  location: str | None = None, first_tasks: list[dict] | None = None,
                  volunteers_needed: int = 0, lat: float | None = None, lon: float | None = None) -> dict:
    """Open an incident with its lead and optional first tasks and call for volunteers.

    Recipe: -
    Needs: supervisor (who becomes lead).
    Does: incident_create -> lead -> task_create for each first task -> alert "call for N volunteers".
          Suggests the fatigue preset of the incident type.
    Logs: each atomic step.
    """
    require_supervisor(actor)
    def body(conn):
        res = Result()
        inc = incidents.incident_create(conn, actor, name, type, location, lat, lon)
        iid = inc["incident_id"]
        if actor is not None:
            incidents.incident_add_member(conn, actor, iid, actor["id"], "lead")
        for t in first_tasks or []:
            tasks.task_create(conn, actor, iid, **t)
            res.done.append(f"Task {t['title']} created")
        if volunteers_needed:
            info.alert_raise(conn, actor, "info", f"{name}: call for {volunteers_needed} volunteers", iid)
            res.done.append(f"Call for {volunteers_needed} volunteers")
        res.done.insert(0, f"Incident {name} opened")
        if inc["suggested_preset"] != "default":
            res.suggestions.append(f"Apply the '{inc['suggested_preset']}' fatigue preset?")
        res.data["incident_id"] = iid
        return res
    return _run(conn, body)


@tool("complete_task", kind="recipe", risk="medium")
def complete_task(conn: sqlite3.Connection, actor: dict | None, task_id: int) -> dict:
    """Mark a task finished and release the people on it.

    Recipe: -
    Needs: supervisor or the task's lead volunteer.
    Does: unassign everyone -> each person with no other task goes resting -> task done (actual duration logged).
    Logs: each atomic step.
    """
    def body(conn):
        res = Result()
        t = must(conn, "tasks", task_id, "Task")
        op = actor                      # who the atomic steps run as
        if actor is not None and actor.get("role") != "supervisor":
            if not row(conn, "SELECT 1 AS x FROM assignments WHERE task_id = ? AND person_id = ? AND is_lead = 1 "
                             "AND ended_at IS NULL", (task_id, actor["id"])):
                raise ToolError("Only a supervisor or the task's lead can finish this task.")
            log(conn, actor, "complete_task", f"{actor['name']} (lead) reports {t['title']} finished",
                incident_id=t["incident_id"])
            op = None                   # the lead's report is carried out by the system
        for a in tasks.assigned(conn, task_id):
            tasks.unassign(conn, op, task_id, a["person_id"], "task finished")
            if not people.active_assignments(conn, a["person_id"]):
                people.person_set_duty(conn, op, a["person_id"], "resting")
            res.done.append(f"{a['name']} released")
        tasks.task_set_status(conn, op, task_id, "done")
        hours = (clock.now() - clock.parse(t["started_at"])).total_seconds() / 3600
        res.done.insert(0, f"{t['title']} finished after {hours:.1f} h")
        info.alert_close(conn, None, key=f"unattended:{task_id}")
        return res
    return _run(conn, body)


def _close(conn, actor, incident_id: int, force: bool, res: Result) -> dict:
    inc = must(conn, "incidents", incident_id, "Incident")
    if not force:
        raise BigChange(f"Closing {inc['name']} releases everyone in it and closes its tasks. Repeat with force to "
                        f"close it.")
    working = sorted({a["person_id"] for t in rows(conn, "SELECT id FROM tasks WHERE incident_id = ?", (incident_id,))
                      for a in tasks.assigned(conn, t["id"])})
    for pid in working:
        _release(conn, actor, pid, replace=False, res=res, exclude=set(working))
    for t in rows(conn, "SELECT * FROM tasks WHERE incident_id = ? AND status != 'done'", (incident_id,)):
        tasks.task_set_status(conn, actor, t["id"], "done", "incident closed")
    for a in rows(conn, "SELECT id FROM alerts WHERE incident_id = ? AND closed_at IS NULL", (incident_id,)):
        info.alert_close(conn, actor, alert_id=a["id"])
    return inc


@tool("close_incident", kind="recipe", risk="high")
def close_incident(conn: sqlite3.Connection, actor: dict | None, incident_id: int, force: bool = False) -> dict:
    """Close an incident: release everyone without replacements, close its tasks and alerts.

    Recipe: -
    Needs: supervisor; a big change, so force.
    Does: release each person working in it (no replacements) -> every open task done -> alerts closed ->
          incident closed.
    Logs: each atomic step.
    """
    require_supervisor(actor)
    def body(conn):
        res = Result()
        inc = _close(conn, actor, incident_id, force, res)
        incidents.incident_set_status(conn, actor, incident_id, "closed")
        res.done.append(f"Incident {inc['name']} closed")
        return res
    return _run(conn, body)


@tool("delete_incident", kind="recipe", risk="high")
def delete_incident(conn: sqlite3.Connection, actor: dict | None, incident_id: int, force: bool = False) -> dict:
    """Delete an incident. Always warns and suggests closing instead.

    Recipe: -
    Needs: supervisor; force.
    Does: the close steps (release everyone, close tasks) -> incident_delete. The log keeps the history.
    Logs: each atomic step.
    """
    require_supervisor(actor)
    def body(conn):
        res = Result()
        inc = must(conn, "incidents", incident_id, "Incident")
        if not force:
            raise BigChange(f"Deleting {inc['name']} removes its tasks and records. Close it instead "
                            f"(close_incident), or repeat with force to delete.")
        _close(conn, actor, incident_id, True, res)
        incidents.incident_delete(conn, actor, incident_id, force=True)
        res.done.append(f"Incident {inc['name']} deleted")
        return res
    return _run(conn, body)


# ---------------------------------------------------------------- supplies and victims
@tool("change_stock", kind="recipe", risk="low")
def change_stock(conn: sqlite3.Connection, actor: dict | None, item: str, qty: float, place: str,
                 reason: str = "", incident_id: int | None = None) -> dict:
    """Add (qty > 0) or remove (qty < 0) stock by names; unknown items and places are created.

    Recipe: -
    Needs: supervisor; removing no more than there is.
    Does: item_get_or_create -> place_get_or_create -> stock_adjust -> below minimum: warning alert.
          Removing more than 25 % of what a place holds is reported as medium risk.
    Logs: each atomic step.
    """
    def body(conn):
        res = Result()
        it = supplies.item_get_or_create(conn, actor, item, incident_id=incident_id)
        pl = supplies.place_get_or_create(conn, actor, place, incident_id=incident_id)
        for x, kind in ((it, "item"), (pl, "place")):
            if x["created"]:
                res.warnings.append(f"New {kind} {x['name']} created; its details are on the completion list.")
        out = supplies.stock_adjust(conn, actor, it["item_id"], pl["place_id"], qty, reason, incident_id)
        res.done.append(f"{it['name']} at {pl['name']}: {float(qty):+g} -> {out['qty']:g}")
        res.data["risk"] = "medium" if qty < 0 and out["share_of_stock"] > 0.25 else "low"
        if out["below_minimum"]:
            msg = f"{it['name']} at {pl['name']} is below its minimum ({out['qty']:g} < {out['min_level']:g})."
            res.warnings.append(msg)
            info.alert_raise(conn, actor, "warning", msg, incident_id, key=f"stock:{it['item_id']}:{pl['place_id']}")
        else:
            info.alert_close(conn, None, key=f"stock:{it['item_id']}:{pl['place_id']}")
        return res
    return _run(conn, body)


@tool("transfer_stock", kind="recipe", risk="low")
def transfer_stock(conn: sqlite3.Connection, actor: dict | None, item: str, qty: float, from_place: str,
                   to_place: str, incident_id: int | None = None) -> dict:
    """Move stock between places by names.

    Recipe: -
    Needs: supervisor; qty > 0; the source holds enough; the item and source place exist.
    Does: stock_adjust(from, -qty) -> stock_adjust(to, +qty) (destination created if new) -> minimum checks.
    Logs: each atomic step.
    """
    def body(conn):
        res = Result()
        if float(qty) <= 0:
            raise ToolError("Transfer a quantity above 0.")
        it = supplies.item_get_or_create(conn, actor, item)
        if it["created"]:
            raise ToolError(f"There is no item called {item} to transfer.")
        src = supplies.place_get_or_create(conn, actor, from_place)
        if src["created"]:
            raise ToolError(f"There is no place called {from_place}.")
        dst = supplies.place_get_or_create(conn, actor, to_place, incident_id=incident_id)
        a = supplies.stock_adjust(conn, actor, it["item_id"], src["place_id"], -float(qty), f"to {dst['name']}",
                                  incident_id)
        b = supplies.stock_adjust(conn, actor, it["item_id"], dst["place_id"], float(qty), f"from {src['name']}",
                                  incident_id)
        res.done.append(f"{float(qty):g} {it['name']}: {src['name']} -> {dst['name']}")
        for out, pl in ((a, src), (b, dst)):
            key = f"stock:{it['item_id']}:{pl['place_id']}"
            if out["below_minimum"]:
                msg = f"{it['name']} at {pl['name']} is below its minimum ({out['qty']:g} < {out['min_level']:g})."
                res.warnings.append(msg)
                info.alert_raise(conn, actor, "warning", msg, incident_id, key=key)
            else:
                info.alert_close(conn, None, key=key)
        return res
    return _run(conn, body)


@tool("update_victims", kind="recipe", risk="low")
def update_victims(conn: sqlite3.Connection, actor: dict | None, incident_id: int, status: str, count: int = 1,
                   name: str | None = None, note: str | None = None) -> dict:
    """Update the incident's victim information (a named person or a count in a category).

    Recipe: -
    Needs: supervisor (volunteer reports arrive as approvals or, in autopilot mode, run as the autopilot).
    Does: victims_update -> more missing than before: critical alert; nobody missing any more: alert closed.
    Logs: each atomic step.
    """
    def body(conn):
        res = Result()
        before = info.victim_totals(conn, incident_id).get("missing", 0)
        out = info.victims_update(conn, actor, incident_id, status, count, name, note)
        after = out["totals"].get("missing", 0)
        res.done.append(f"Victims: {name or count} {status}")
        if after > before:
            msg = f"{after} people missing in this incident."
            res.warnings.append(msg)
            info.alert_close(conn, None, key=f"missing:{incident_id}")
            info.alert_raise(conn, actor, "critical", msg, incident_id, key=f"missing:{incident_id}")
        elif after == 0:
            info.alert_close(conn, None, key=f"missing:{incident_id}")
        res.data["totals"] = out["totals"]
        return res
    return _run(conn, body)


# ---------------------------------------------------------------- crisis rotation (used by the autopilot)
def crisis_keep(conn: sqlite3.Connection, task: dict, people_on: list[dict], rng: random.Random | None = None
                ) -> list[int]:
    """TREE 7.2: who stays on a task when everyone is at 100 % and nobody can replace them.
    At least crisis_min_share of the headcount (rounded up, min 1); fewest hours in 24 h first, random among equals."""
    rng = rng or random.Random()
    keep_n = max(1, math.ceil(db.rule(conn, "crisis_min_share") * task["headcount"]))
    scored = [(rules.fatigue(conn, p["person_id"])["hours_24h"], rng.random(), p["person_id"]) for p in people_on]
    return [pid for _, _, pid in sorted(scored)[:keep_n]]
