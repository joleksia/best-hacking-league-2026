"""Tasks and assignments."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from .. import clock, db, rules
from .base import ToolError, is_supervisor, log, must, require_self_or_supervisor, require_supervisor, rows, tool

TASK_TYPES = ("ongoing", "job", "taper")
STATUSES = ("open", "staffed", "unattended", "overdue", "done")


@tool("task_create", risk="low")
def task_create(conn: sqlite3.Connection, actor: dict | None, incident_id: int, title: str, type: str = "job",
                skill: str | None = None, headcount: int = 1, place: str | None = None,
                estimate_h: float | None = None, rotation_h: float | None = None,
                language: str | None = None) -> dict:
    """Create a task in an active incident.

    Recipe: open_incident (first tasks); the assistant's "create a task".
    Needs: supervisor; an active incident; a title; type ongoing, job or taper; headcount >= 1; estimate > 0 if given.
    Does: creates the task (open); with an estimate sets expected_end = now + estimate.
    Logs: "Task created: <title> (<type>[, ~<h> h])".
    """
    require_supervisor(actor)
    inc = must(conn, "incidents", incident_id, "Incident")
    if inc["status"] != "active":
        raise ToolError(f"Incident {inc['name']} is {inc['status']}; reopen it first.")
    title = (title or "").strip()
    if not title:
        raise ToolError("A task needs a title.")
    if type not in TASK_TYPES:
        raise ToolError("Task type must be ongoing, job or taper.")
    if int(headcount) < 1:
        raise ToolError("Headcount must be at least 1.")
    if estimate_h is not None and float(estimate_h) <= 0:
        raise ToolError("The estimate must be more than 0 hours.")
    now = clock.now()
    end = clock.iso(now + timedelta(hours=float(estimate_h))) if estimate_h else None
    tid = conn.execute("INSERT INTO tasks(incident_id, title, type, skill, language, headcount, place, started_at, "
                       "estimate_h, expected_end, rotation_h) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (incident_id, title, type, (skill or None) and skill.strip().lower(), language,
                        int(headcount), place, clock.iso(now), estimate_h, end, rotation_h)).lastrowid
    est = f", ~{estimate_h:g} h" if estimate_h else ""
    log(conn, actor, "task_create", f"Task created: {title} ({type}{est})", incident_id=incident_id,
        data={"task_id": tid})
    return {"task_id": tid, "expected_end": end}


@tool("task_set_status", risk="low")
def task_set_status(conn: sqlite3.Connection, actor: dict | None, task_id: int, status: str,
                    note: str = "") -> dict:
    """Change a task's status.

    Recipe: complete_task (done), release (unattended).
    Needs: supervisor, or the task's lead volunteer for done; status one of open, staffed, unattended, overdue, done;
           done needs nobody assigned (complete_task unassigns first).
    Does: sets the status; done also stores done_at.
    Logs: "Task <title>: <status>".
    """
    t = must(conn, "tasks", task_id, "Task")
    if status not in STATUSES:
        raise ToolError(f"Unknown task status {status}.")
    if not is_supervisor(actor):
        lead = conn.execute("SELECT 1 FROM assignments WHERE task_id = ? AND person_id = ? AND is_lead = 1 "
                            "AND ended_at IS NULL", (task_id, actor["id"])).fetchone()
        if not (lead and status == "done"):
            raise ToolError("Only a supervisor or the task's lead can change this task.")
    if status == "done" and assigned(conn, task_id):
        raise ToolError(f"People are still assigned to {t['title']}. Use complete_task, which releases them.")
    conn.execute("UPDATE tasks SET status = ?, done_at = ? WHERE id = ?",
                 (status, clock.iso(clock.now()) if status == "done" else None, task_id))
    log(conn, actor, "task_set_status", f"Task {t['title']}: {status}" + (f" ({note})" if note else ""),
        incident_id=t["incident_id"], data={"task_id": task_id, "status": status})
    return {"task_id": task_id, "status": status}


@tool("task_extend", risk="low")
def task_extend(conn: sqlite3.Connection, actor: dict | None, task_id: int, hours: float,
                confirmed: bool = True) -> dict:
    """Move a task's expected end later.

    Recipe: answer to a task check card (Extend); autopilot auto-extension of ongoing tasks.
    Needs: supervisor (or the autopilot); hours > 0; the task not done.
    Does: expected_end = max(now, expected_end) + hours; counts the extension; overdue tasks go back to staffed/open.
    Logs: "Task <title> extended by <h> h (confirmed | automatic, not confirmed)".
    """
    require_supervisor(actor)
    t = must(conn, "tasks", task_id, "Task")
    if t["status"] == "done":
        raise ToolError(f"{t['title']} is already done.")
    if float(hours) <= 0:
        raise ToolError("Extend by more than 0 hours.")
    now = clock.now()
    base_t = max(now, clock.parse(t["expected_end"])) if t["expected_end"] else now
    end = clock.iso(base_t + timedelta(hours=float(hours)))
    status = t["status"]
    if status == "overdue":
        status = "staffed" if len(assigned(conn, task_id)) >= t["headcount"] else "open"
    conn.execute("UPDATE tasks SET expected_end = ?, extensions = extensions + 1, status = ?, checked_at = NULL "
                 "WHERE id = ?", (end, status, task_id))
    how = "confirmed" if confirmed else "automatic, not confirmed"
    log(conn, actor, "task_extend", f"Task {t['title']} extended by {hours:g} h ({how})",
        incident_id=t["incident_id"], data={"task_id": task_id, "expected_end": end, "confirmed": confirmed})
    return {"task_id": task_id, "expected_end": end}


def assigned(conn: sqlite3.Connection, task_id: int) -> list[dict]:
    return rows(conn, "SELECT a.*, p.name FROM assignments a JOIN people p ON p.id = a.person_id "
                      "WHERE a.task_id = ? AND a.ended_at IS NULL ORDER BY a.id", (task_id,))


def check_fit(conn: sqlite3.Connection, task: dict, person: dict) -> list[str]:
    """Reasons the person does not fit the task; empty = fits. Used by assign and by the replacement search."""
    reasons = []
    if task["skill"] and not conn.execute("SELECT 1 FROM person_skills WHERE person_id = ? AND skill = ?",
                                          (person["id"], task["skill"])).fetchone():
        reasons.append(f"no skill '{task['skill']}'")
    if task["language"] and task["language"] not in (person["languages"] or "").split(","):
        reasons.append(f"does not speak '{task['language']}'")
    return reasons


def rotation_h(conn: sqlite3.Connection, task: dict) -> float:
    """How long one person's stint on the task is planned for: the task's rotation_h, or by default the time a
    fresh person can work before reaching assign_max (8 h x 90 % = 7.2 h with the defaults)."""
    return task["rotation_h"] or db.rule(conn, "max_continuous_h") * db.rule(conn, "assign_max") / 100


def plan_until(conn: sqlite3.Connection, task: dict) -> datetime:
    """The time to check a person's fatigue against: the task's expected end, but never later than one stint
    (rotation_h); a longer task is covered by rotating people, not by one person working past the limits."""
    now = clock.now()
    stint = now + timedelta(hours=rotation_h(conn, task))
    if task["expected_end"] and clock.parse(task["expected_end"]) > now:
        return min(clock.parse(task["expected_end"]), stint)
    return stint


@tool("assign", risk="low")
def assign(conn: sqlite3.Connection, actor: dict | None, task_id: int, person_id: int, lead: bool = False,
           force: bool = False) -> dict:
    """Put a person on a task.

    Recipe: assign_to_task (which also sets the person on duty), replace.
    Needs: supervisor; task not done; person active and ON DUTY (person_set_duty first); not already on another
           task; projected fatigue at the task's planned end <= assign_max (90 %), skill and language fit -
           otherwise only with force, which assigns with warnings.
    Does: creates the assignment; task becomes staffed when it reaches its headcount.
    Logs: "<name> assigned to <task>" (+ "forced: <reasons>").
    """
    require_supervisor(actor)
    t = must(conn, "tasks", task_id, "Task")
    p = must(conn, "people", person_id, "Person")
    if t["status"] == "done":
        raise ToolError(f"{t['title']} is already done.")
    if p["duty"] != "on":
        raise ToolError(f"{p['name']} is not on duty. Set them on duty first, or use assign_to_task.")
    current = conn.execute("SELECT t.title FROM assignments a JOIN tasks t ON t.id = a.task_id WHERE a.person_id = ? "
                           "AND a.ended_at IS NULL", (person_id,)).fetchone()
    if current:
        raise ToolError(f"{p['name']} is already on {current['title']}. Unassign them there first.")
    reasons = check_fit(conn, t, p)
    proj = rules.projected(conn, person_id, plan_until(conn, t))
    if proj["pct"] > db.rule(conn, "assign_max"):
        reasons.append(f"fatigue would reach {proj['pct']} % (limit {db.rule(conn, 'assign_max'):g} %)")
    if reasons and not force:
        raise ToolError(f"{p['name']} cannot take {t['title']}: {'; '.join(reasons)}. Use force to assign anyway.")
    conn.execute("INSERT INTO assignments(task_id, person_id, is_lead, assigned_at) VALUES (?, ?, ?, ?)",
                 (task_id, person_id, int(lead), clock.iso(clock.now())))
    if len(assigned(conn, task_id)) >= t["headcount"] and t["status"] in ("open", "unattended"):
        conn.execute("UPDATE tasks SET status = 'staffed' WHERE id = ?", (task_id,))
    warnings = [f"{p['name']} assigned despite: {r}" for r in reasons]
    log(conn, actor, "assign", f"{p['name']} assigned to {t['title']}" + (f" (forced: {'; '.join(reasons)})"
                                                                          if reasons else ""),
        incident_id=t["incident_id"], data={"task_id": task_id, "person_id": person_id, "forced": bool(reasons)})
    return {"task_id": task_id, "person_id": person_id, "warnings": warnings, "projected_pct": proj["pct"]}


@tool("unassign", risk="low")
def unassign(conn: sqlite3.Connection, actor: dict | None, task_id: int, person_id: int, reason: str = "") -> dict:
    """Take a person off one task.

    Recipe: release (all tasks), replace (one task), complete_task.
    Needs: supervisor, or the person themself; the person is on that task.
    Does: ends the assignment; a staffed task below its headcount goes back to open. Duty is NOT changed
          (release does that).
    Logs: "<name> unassigned from <task>[: reason]".
    """
    require_self_or_supervisor(actor, person_id)
    t = must(conn, "tasks", task_id, "Task")
    a = conn.execute("SELECT id FROM assignments WHERE task_id = ? AND person_id = ? AND ended_at IS NULL",
                     (task_id, person_id)).fetchone()
    p = must(conn, "people", person_id, "Person")
    if not a:
        raise ToolError(f"{p['name']} is not on {t['title']}.")
    conn.execute("UPDATE assignments SET ended_at = ? WHERE id = ?", (clock.iso(clock.now()), a["id"]))
    if t["status"] == "staffed" and len(assigned(conn, task_id)) < t["headcount"]:
        conn.execute("UPDATE tasks SET status = 'open' WHERE id = ?", (task_id,))
    log(conn, actor, "unassign", f"{p['name']} unassigned from {t['title']}" + (f": {reason}" if reason else ""),
        incident_id=t["incident_id"], data={"task_id": task_id, "person_id": person_id})
    return {"task_id": task_id, "person_id": person_id, "left": len(assigned(conn, task_id))}
