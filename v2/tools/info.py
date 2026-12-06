"""Alerts, victims, incident notes and the completion list: information tools."""
from __future__ import annotations

import sqlite3

from .. import clock
from .base import ToolError, is_supervisor, log, must, require_supervisor, rows, tool

VICTIM_STATUSES = ("injured", "hospitalized", "missing", "found", "other")


@tool("alert_raise", risk="low")
def alert_raise(conn: sqlite3.Connection, actor: dict | None, level: str, text: str,
                incident_id: int | None = None, key: str | None = None) -> dict:
    """Raise an alert for supervisors (dashboard + notifications).

    Recipe: release (unattended task), autopilot (fatigue, staff exhausted), stock below minimum, missing victims.
    Needs: level info, warning or critical; text.
    Does: creates the alert; with a key, an alert with the same key that is still open is not repeated.
    Logs: "Alert (<level>): <text>" (only when created).
    """
    if level not in ("info", "warning", "critical"):
        raise ToolError("Alert level must be info, warning or critical.")
    if key and conn.execute("SELECT 1 FROM alerts WHERE key = ? AND closed_at IS NULL", (key,)).fetchone():
        return {"alert_id": None, "repeated": True}
    aid = conn.execute("INSERT INTO alerts(incident_id, level, text, key, created_at) VALUES (?, ?, ?, ?, ?)",
                       (incident_id, level, text, key, clock.iso(clock.now()))).lastrowid
    log(conn, actor, "alert_raise", f"Alert ({level}): {text}", incident_id=incident_id, data={"alert_id": aid})
    return {"alert_id": aid, "repeated": False}


@tool("alert_close", risk="low")
def alert_close(conn: sqlite3.Connection, actor: dict | None, alert_id: int | None = None,
                key: str | None = None) -> dict:
    """Close an alert by id, or every open alert with a key (the condition is over).

    Recipe: autopilot (condition cleared), dashboard "dismiss".
    Needs: supervisor; an id or a key.
    Does: sets closed_at.
    Logs: nothing (closing is not an operational change).
    """
    require_supervisor(actor)
    if alert_id is None and key is None:
        raise ToolError("Give an alert id or key.")
    n = conn.execute("UPDATE alerts SET closed_at = ? WHERE closed_at IS NULL AND (id = ? OR key = ?)",
                     (clock.iso(clock.now()), alert_id, key)).rowcount
    return {"closed": n}


@tool("victims_update", risk="low")
def victims_update(conn: sqlite3.Connection, actor: dict | None, incident_id: int, status: str, count: int = 1,
                   name: str | None = None, note: str | None = None) -> dict:
    """Record victims on an incident: a named person's status, or a number of unnamed people in a category.

    Recipe: update_victims; volunteer "report a victim" (goes through Approvals unless autopilot mode).
    Needs: supervisor; status injured, hospitalized, missing, found or other; count >= 1.
    Does: named - creates or updates that person's record; unnamed - adds `count` records. Returns the incident's
          new totals (the update_victims recipe raises or closes the alerts).
    Logs: "Victims <incident>: <name or count> <status>".
    """
    require_supervisor(actor)
    inc = must(conn, "incidents", incident_id, "Incident")
    if status not in VICTIM_STATUSES:
        raise ToolError(f"Status must be one of: {', '.join(VICTIM_STATUSES)}.")
    if int(count) < 1:
        raise ToolError("Count must be at least 1.")
    now = clock.iso(clock.now())
    if name:
        existing = conn.execute("SELECT id, status FROM victims WHERE incident_id = ? AND name = ?",
                                (incident_id, name.strip())).fetchone()
        if existing:
            conn.execute("UPDATE victims SET status = ?, note = COALESCE(?, note), updated_at = ? WHERE id = ?",
                         (status, note, now, existing["id"]))
        else:
            conn.execute("INSERT INTO victims(incident_id, name, status, note, updated_at) VALUES (?, ?, ?, ?, ?)",
                         (incident_id, name.strip(), status, note, now))
        what = name.strip()
    else:
        conn.executemany("INSERT INTO victims(incident_id, status, note, updated_at) VALUES (?, ?, ?, ?)",
                         [(incident_id, status, note, now)] * int(count))
        what = f"{int(count)} people"
    log(conn, actor, "victims_update", f"Victims {inc['name']}: {what} {status}", incident_id=incident_id,
        data={"status": status, "count": int(count), "name": name})
    return {"totals": victim_totals(conn, incident_id)}


def victim_totals(conn: sqlite3.Connection, incident_id: int) -> dict[str, int]:
    return {r["status"]: r["n"] for r in rows(conn, "SELECT status, COUNT(*) AS n FROM victims WHERE incident_id = ? "
                                                    "GROUP BY status", (incident_id,))}


@tool("incident_note_add", risk="low")
def incident_note_add(conn: sqlite3.Connection, actor: dict | None, incident_id: int, summary: str,
                      importance: str = "info", original: str | None = None) -> dict:
    """Add a status note to an incident (from a volunteer report or a supervisor).

    Recipe: volunteer free-text report (after the model summarises it).
    Needs: an incident; importance info, action or urgent; volunteers may add notes only to incidents they are in.
    Does: stores the note; action/urgent notes are also returned so the caller creates an approval or alert.
    Logs: "Note (<importance>): <summary>".
    """
    must(conn, "incidents", incident_id, "Incident")
    if importance not in ("info", "action", "urgent"):
        raise ToolError("Importance must be info, action or urgent.")
    if not is_supervisor(actor) and not conn.execute(
            "SELECT 1 FROM incident_members WHERE incident_id = ? AND person_id = ?", (incident_id, actor["id"])).fetchone():
        raise ToolError("You can report only on incidents you are part of.")
    nid = conn.execute("INSERT INTO incident_notes(incident_id, person_id, importance, summary, original, created_at) "
                       "VALUES (?, ?, ?, ?, ?, ?)", (incident_id, actor["id"] if actor else None, importance,
                                                     summary.strip(), original, clock.iso(clock.now()))).lastrowid
    log(conn, actor, "incident_note_add", f"Note ({importance}): {summary.strip()[:200]}", incident_id=incident_id,
        data={"note_id": nid})
    return {"note_id": nid, "importance": importance}


@tool("missing_info_fill", risk="low")
def missing_info_fill(conn: sqlite3.Connection, actor: dict | None, subject: str, field: str) -> dict:
    """Mark a completion-list item as filled.

    Recipe: the grouped "Complete missing information" task.
    Needs: supervisor.
    Does: sets filled_at (the value itself is saved by the tool that owns it, e.g. person_set_skills).
    Logs: nothing.
    """
    require_supervisor(actor)
    n = conn.execute("UPDATE missing_info SET filled_at = ? WHERE subject = ? AND field = ? AND filled_at IS NULL",
                     (clock.iso(clock.now()), subject, field)).rowcount
    return {"filled": n}
