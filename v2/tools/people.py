"""People: create, skills, duty status, self-reported tiredness."""
from __future__ import annotations

import sqlite3
from datetime import timedelta

from .. import clock, db
from .base import ToolError, log, must, require_self_or_supervisor, require_supervisor, row, rows, tool


@tool("person_create", risk="low")
def person_create(conn: sqlite3.Connection, actor: dict | None, name: str, phone: str = "",
                  role: str = "volunteer", incident_id: int | None = None) -> dict:
    """Add a person with the minimum data.

    Recipe: onboard_volunteer.
    Needs: supervisor; a name; role supervisor or volunteer.
    Does: creates the person (available, off duty); every important field left empty (phone, blood type,
          emergency contact, languages, skills, special needs) goes on the completion list.
    Logs: "Person created: <name>".
    """
    require_supervisor(actor)
    name = (name or "").strip()
    if not name:
        raise ToolError("A name is needed to add a person.")
    if role not in ("supervisor", "volunteer"):
        raise ToolError("Role must be supervisor or volunteer.")
    pid = conn.execute("INSERT INTO people(name, phone, role) VALUES (?, ?, ?)",
                       (name, (phone or "").strip(), role)).lastrowid
    missing = ["blood type", "emergency contact", "languages", "skills", "special needs"]
    if not (phone or "").strip():
        missing.insert(0, "phone")
    conn.executemany("INSERT OR IGNORE INTO missing_info(incident_id, subject, field) VALUES (?, ?, ?)",
                     [(incident_id, f"person:{pid}", f) for f in missing])
    log(conn, actor, "person_create", f"Person created: {name} ({role})", incident_id=incident_id,
        data={"person_id": pid, "missing": missing})
    return {"person_id": pid, "missing": missing}


@tool("person_set_skills", risk="low")
def person_set_skills(conn: sqlite3.Connection, actor: dict | None, person_id: int,
                      skills: dict[str, int] | None = None, languages: list[str] | None = None) -> dict:
    """Add or update skills (level 1-3) and languages.

    Recipe: onboard_volunteer.
    Needs: supervisor, or the person themself; levels 1-3.
    Does: upserts each skill; replaces the language list if given; marks those fields filled on the completion list.
    Logs: "Skills updated: <name>".
    """
    require_self_or_supervisor(actor, person_id)
    p = must(conn, "people", person_id, "Person")
    for skill, lvl in (skills or {}).items():
        if not 1 <= int(lvl) <= 3:
            raise ToolError(f"Skill level for {skill} must be 1, 2 or 3.")
        conn.execute("INSERT INTO person_skills VALUES (?, ?, ?) ON CONFLICT(person_id, skill) "
                     "DO UPDATE SET level = excluded.level", (person_id, skill.strip().lower(), int(lvl)))
    filled = []
    if skills:
        filled.append("skills")
    if languages:
        conn.execute("UPDATE people SET languages = ? WHERE id = ?",
                     (",".join(sorted({l.strip().lower() for l in languages if l.strip()})), person_id))
        filled.append("languages")
    if filled:
        conn.execute(f"UPDATE missing_info SET filled_at = ? WHERE subject = ? AND field IN "
                     f"({','.join('?' * len(filled))}) AND filled_at IS NULL",
                     (clock.iso(clock.now()), f"person:{person_id}", *filled))
    log(conn, actor, "person_set_skills", f"Skills updated: {p['name']}",
        data={"person_id": person_id, "skills": skills, "languages": languages})
    return {"person_id": person_id}


def active_assignments(conn: sqlite3.Connection, person_id: int) -> list[dict]:
    return rows(conn, "SELECT a.*, t.title, t.incident_id FROM assignments a JOIN tasks t ON t.id = a.task_id "
                      "WHERE a.person_id = ? AND a.ended_at IS NULL ORDER BY a.id", (person_id,))


@tool("person_set_duty", risk="low")
def person_set_duty(conn: sqlite3.Connection, actor: dict | None, person_id: int, duty: str,
                    force: bool = False) -> dict:
    """Set a person on duty, off duty or resting.

    Recipe: release (off/resting), assign_to_task (on), replace.
    Needs: supervisor, or the person themself; going off duty or resting needs no active assignment (unassign
           first, or use release); going on duty while resting until later needs force.
    Does: on - opens a duty interval; off - closes it; resting - closes it and rests for min_rest_h.
    Logs: "<name>: on duty | off duty | resting until <time>".
    """
    require_self_or_supervisor(actor, person_id)
    if duty not in ("on", "off", "resting"):
        raise ToolError("Duty must be on, off or resting.")
    p = must(conn, "people", person_id, "Person")
    if not p["active"]:
        raise ToolError(f"{p['name']} is not active.")
    now = clock.now()
    warnings: list[str] = []
    if duty == "on":
        if p["duty"] == "on":
            return {"person_id": person_id, "changed": False, "warnings": []}
        if p["duty"] == "resting" and p["resting_until"] and clock.parse(p["resting_until"]) > now:
            if not force:
                raise ToolError(f"{p['name']} is resting until {p['resting_until'][11:16]}. Use force to call "
                                f"them in anyway.")
            warnings.append(f"{p['name']} was called in during their rest.")
        conn.execute("UPDATE people SET duty = 'on', resting_until = NULL WHERE id = ?", (person_id,))
        conn.execute("INSERT INTO duty_log(person_id, started) VALUES (?, ?)", (person_id, clock.iso(now)))
        text = f"{p['name']}: on duty"
    else:
        open_tasks = active_assignments(conn, person_id)
        if open_tasks:
            titles = ", ".join(a["title"] for a in open_tasks)
            raise ToolError(f"{p['name']} is still assigned to: {titles}. Unassign first, or use release.")
        conn.execute("UPDATE duty_log SET ended = ? WHERE person_id = ? AND ended IS NULL",
                     (clock.iso(now), person_id))
        until = clock.iso(now + timedelta(hours=db.rule(conn, "min_rest_h"))) if duty == "resting" else None
        conn.execute("UPDATE people SET duty = ?, resting_until = ? WHERE id = ?", (duty, until, person_id))
        text = f"{p['name']}: " + (f"resting until {until[11:16]}" if until else "off duty")
    log(conn, actor, "person_set_duty", text, data={"person_id": person_id, "duty": duty, "force": force})
    return {"person_id": person_id, "changed": True, "warnings": warnings}


@tool("person_report_tired", risk="low")
def person_report_tired(conn: sqlite3.Connection, actor: dict | None, person_id: int, level: int) -> dict:
    """Store self-reported tiredness 1 (fresh) to 5 (exhausted).

    Recipe: volunteer update "I'm tired".
    Needs: the person themself or a supervisor; level 1-5.
    Does: stores the level with the time; it counts in fatigue for 12 h when self_report is on.
    Logs: "<name> reports tiredness <level>/5".
    """
    require_self_or_supervisor(actor, person_id)
    if not 1 <= int(level) <= 5:
        raise ToolError("Tiredness is 1 (fresh) to 5 (exhausted).")
    p = must(conn, "people", person_id, "Person")
    conn.execute("UPDATE people SET self_tired = ?, self_tired_at = ? WHERE id = ?",
                 (int(level), clock.iso(clock.now()), person_id))
    log(conn, actor, "person_report_tired", f"{p['name']} reports tiredness {level}/5",
        data={"person_id": person_id, "level": int(level)})
    return {"person_id": person_id, "notify": int(level) >= 4}


@tool("find_people", kind="read")
def find_people(conn: sqlite3.Connection, actor: dict | None, name: str) -> list[dict]:
    """Find people whose name contains the text (case-insensitive, also without Polish letters).

    Recipe: used by every recipe to turn a name into a person.
    Needs: nothing.
    Does: nothing; returns id, name, role, duty.
    Logs: nothing.
    """
    want = _fold(name)
    return [r for r in rows(conn, "SELECT id, name, role, duty FROM people WHERE active = 1 ORDER BY name")
            if want and want in _fold(r["name"])]


_FOLD = str.maketrans("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ", "acelnoszzACELNOSZZ")


def _fold(s: str) -> str:
    return (s or "").translate(_FOLD).lower().strip()


def person_by_id(conn: sqlite3.Connection, person_id: int) -> dict | None:
    return row(conn, "SELECT * FROM people WHERE id = ?", (person_id,))
