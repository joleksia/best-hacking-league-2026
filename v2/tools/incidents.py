"""Incidents (projects) and their members."""
from __future__ import annotations

import sqlite3

from .. import clock
from .base import ToolError, log, must, require_supervisor, rows, tool

INCIDENT_TYPES = ("flood", "fire", "earthquake", "accident", "derailment", "refugees", "other")


@tool("incident_create", risk="medium")
def incident_create(conn: sqlite3.Connection, actor: dict | None, name: str, type: str = "other",
                    location: str | None = None, lat: float | None = None, lon: float | None = None) -> dict:
    """Open a new incident.

    Recipe: open_incident.
    Needs: supervisor; a name not used by another active incident; type flood, fire, earthquake, accident,
           derailment, refugees or other.
    Does: creates the incident (active) and suggests the fatigue preset of its type.
    Logs: "Incident opened: <name> (<type>)".
    """
    require_supervisor(actor)
    name = (name or "").strip()
    if not name:
        raise ToolError("An incident needs a name.")
    if type not in INCIDENT_TYPES:
        raise ToolError(f"Incident type must be one of: {', '.join(INCIDENT_TYPES)}.")
    if conn.execute("SELECT 1 FROM incidents WHERE name = ? AND status != 'closed'", (name,)).fetchone():
        raise ToolError(f"An open incident called {name} already exists.")
    iid = conn.execute("INSERT INTO incidents(name, type, location, lat, lon, started_at) VALUES (?, ?, ?, ?, ?, ?)",
                       (name, type, location, lat, lon, clock.iso(clock.now()))).lastrowid
    log(conn, actor, "incident_create", f"Incident opened: {name} ({type})", incident_id=iid)
    return {"incident_id": iid, "suggested_preset": type if type != "other" else "default"}


@tool("incident_add_member", risk="low")
def incident_add_member(conn: sqlite3.Connection, actor: dict | None, incident_id: int, person_id: int,
                        role: str = "member") -> dict:
    """Add a person to an incident as lead, supervisor or member (or change their role).

    Recipe: open_incident (lead), assign_to_task (member, automatically).
    Needs: supervisor; lead and supervisor roles need a person with the supervisor role.
    Does: upserts the membership; a new lead demotes the previous lead to supervisor.
    Logs: "<name> joins <incident> as <role>".
    """
    require_supervisor(actor)
    inc = must(conn, "incidents", incident_id, "Incident")
    p = must(conn, "people", person_id, "Person")
    if role not in ("lead", "supervisor", "member"):
        raise ToolError("Role must be lead, supervisor or member.")
    if role in ("lead", "supervisor") and p["role"] != "supervisor":
        raise ToolError(f"{p['name']} is a volunteer and cannot be {role} of an incident.")
    if role == "lead":
        conn.execute("UPDATE incident_members SET role = 'supervisor' WHERE incident_id = ? AND role = 'lead'",
                     (incident_id,))
    conn.execute("INSERT INTO incident_members VALUES (?, ?, ?) ON CONFLICT(incident_id, person_id) "
                 "DO UPDATE SET role = excluded.role", (incident_id, person_id, role))
    log(conn, actor, "incident_add_member", f"{p['name']} joins {inc['name']} as {role}", incident_id=incident_id,
        data={"person_id": person_id, "role": role})
    return {"incident_id": incident_id, "person_id": person_id, "role": role}


@tool("incident_set_status", risk="high")
def incident_set_status(conn: sqlite3.Connection, actor: dict | None, incident_id: int, status: str) -> dict:
    """Pause, reopen or close an incident.

    Recipe: close_incident (which releases everyone first).
    Needs: supervisor; closing needs no active assignment in the incident (close_incident does that).
    Does: sets the status; closing stores closed_at.
    Logs: "Incident <name>: <status>".
    """
    require_supervisor(actor)
    inc = must(conn, "incidents", incident_id, "Incident")
    if status not in ("active", "paused", "closed"):
        raise ToolError("Status must be active, paused or closed.")
    if status == "closed":
        busy = conn.execute("SELECT COUNT(*) FROM assignments a JOIN tasks t ON t.id = a.task_id WHERE "
                            "t.incident_id = ? AND a.ended_at IS NULL", (incident_id,)).fetchone()[0]
        if busy:
            raise ToolError(f"{busy} people are still working in {inc['name']}. Use close_incident, which releases "
                            f"them first.")
    conn.execute("UPDATE incidents SET status = ?, closed_at = ? WHERE id = ?",
                 (status, clock.iso(clock.now()) if status == "closed" else None, incident_id))
    log(conn, actor, "incident_set_status", f"Incident {inc['name']}: {status}", incident_id=incident_id)
    return {"incident_id": incident_id, "status": status}


@tool("incident_delete", risk="high")
def incident_delete(conn: sqlite3.Connection, actor: dict | None, incident_id: int, force: bool = False) -> dict:
    """Delete an incident's operational records (tasks, members, victims); the log keeps its history.

    Recipe: delete_incident - always warns and suggests closing instead.
    Needs: supervisor; force (without it the tool refuses and suggests close); nobody working in it.
    Does: removes assignments, tasks, members, victims and places of the incident, then the incident.
    Logs: "Incident deleted (forced): <name>".
    """
    require_supervisor(actor)
    inc = must(conn, "incidents", incident_id, "Incident")
    if not force:
        raise ToolError(f"Deleting {inc['name']} removes its tasks and records. Close it instead, or repeat with "
                        f"force to delete.")
    busy = conn.execute("SELECT COUNT(*) FROM assignments a JOIN tasks t ON t.id = a.task_id WHERE t.incident_id = ? "
                        "AND a.ended_at IS NULL", (incident_id,)).fetchone()[0]
    if busy:
        raise ToolError(f"{busy} people are still working in {inc['name']}. Release them first (close_incident).")
    conn.execute("DELETE FROM assignments WHERE task_id IN (SELECT id FROM tasks WHERE incident_id = ?)", (incident_id,))
    for table in ("tasks", "incident_members", "victims", "incident_notes", "approvals", "alerts", "missing_info"):
        conn.execute(f"DELETE FROM {table} WHERE incident_id = ?", (incident_id,))
    conn.execute("UPDATE places SET incident_id = NULL WHERE incident_id = ?", (incident_id,))
    # old log rows keep their incident_id as history (no foreign key there; editing them would break the chain)
    conn.execute("DELETE FROM incidents WHERE id = ?", (incident_id,))
    log(conn, actor, "incident_delete", f"Incident deleted (forced): {inc['name']}", data={"incident": inc})
    return {"incident_id": incident_id, "deleted": True}


def members(conn: sqlite3.Connection, incident_id: int) -> list[dict]:
    return rows(conn, "SELECT p.*, m.role AS incident_role FROM incident_members m JOIN people p ON p.id = m.person_id "
                      "WHERE m.incident_id = ? ORDER BY m.role, p.name", (incident_id,))
