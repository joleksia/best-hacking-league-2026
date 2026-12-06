"""Projects (operations), tasks, activated shelter sites, occupancy, status updates and notes.

A project is one operation (e.g. "Blackout Mokotów"), open-ended until closed. Phases are
recorded as status updates; a long programme is simply a separate project.

Task priority (computed on read, so waiting time raises it):
    priority = 4*severity(1-5) + 2*vulnerable(0/1) + min(5, waiting_minutes/15) + log2(1 + people_affected)
"""
from __future__ import annotations

import math
import sqlite3
from datetime import datetime
from typing import Any

from .. import db, logbook
from ..i18n import t
from . import ServiceError, notify
from .fatigue import fatigue
from .people import actor_lang, is_supervisor, require_supervisor, skill_level


# ---------------------------------------------------------------- projects
def projects(conn: sqlite3.Connection, status: str | None = None) -> list[dict]:
    sql = """SELECT pr.*, p.full_name AS lead_name,
             (SELECT COUNT(*) FROM tasks x WHERE x.project_id = pr.id AND x.status NOT IN ('done','cancelled')) AS open_tasks,
             (SELECT COUNT(*) FROM sites s WHERE s.project_id = pr.id AND s.status != 'closed') AS open_sites,
             (SELECT group_concat(p2.full_name, ', ') FROM project_supervisors ps JOIN people p2 ON p2.id = ps.person_id
              WHERE ps.project_id = pr.id) AS supervisor_names
             FROM projects pr LEFT JOIN people p ON p.id = pr.lead_id"""
    params: list[Any] = []
    if status:
        sql += " WHERE pr.status = ?"
        params.append(status)
    return db.rows(conn, sql + " ORDER BY pr.status = 'active' DESC, pr.starts_at DESC", params)


def project(conn: sqlite3.Connection, project_id: int) -> dict | None:
    p = db.row(conn, """SELECT pr.*, p.full_name AS lead_name, o.name AS org_name FROM projects pr
                        LEFT JOIN people p ON p.id = pr.lead_id JOIN organizations o ON o.id = pr.org_id
                        WHERE pr.id = ?""", (project_id,))
    if p:
        p["supervisors"] = supervisors(conn, project_id)
    return p


# ---------------------------------------------------------------- supervisors (many per project, many projects each)
def supervisors(conn: sqlite3.Connection, project_id: int) -> list[dict]:
    return db.rows(conn, """SELECT p.id, p.full_name, p.phone FROM project_supervisors ps JOIN people p ON p.id = ps.person_id
                            WHERE ps.project_id = ? AND p.active = 1 ORDER BY p.full_name""", (project_id,))


def supervised_projects(conn: sqlite3.Connection, person_id: int) -> list[dict]:
    return db.rows(conn, """SELECT pr.id, pr.name, pr.status FROM project_supervisors ps JOIN projects pr
                            ON pr.id = ps.project_id WHERE ps.person_id = ? ORDER BY pr.status, pr.id DESC""",
                   (person_id,))


def least_loaded_supervisor(conn: sqlite3.Connection) -> int | None:
    """The active supervisor with the fewest active projects (used when the AI opens an incident)."""
    return db.scalar(conn, """SELECT p.id FROM people p WHERE p.active = 1 AND p.role = 'supervisor'
                              ORDER BY (SELECT COUNT(*) FROM project_supervisors ps JOIN projects pr ON pr.id = ps.project_id
                                        WHERE ps.person_id = p.id AND pr.status = 'active'), p.id LIMIT 1""")


def add_supervisor(conn: sqlite3.Connection, project_id: int, person_id: int, actor: dict) -> None:
    require_supervisor(actor, actor_lang(actor))
    person = db.row(conn, "SELECT full_name, role, active FROM people WHERE id = ?", (person_id,))
    if not person or person["role"] != "supervisor" or not person["active"]:
        raise ServiceError(t("err_not_supervisor", actor_lang(actor)))
    with db.tx(conn):
        cur = conn.execute("INSERT OR IGNORE INTO project_supervisors (project_id, person_id, added_at) VALUES (?, ?, ?)",
                           (project_id, person_id, db.ts()))
        if cur.rowcount:
            logbook.add(conn, "status", t("log_supervisor_added", "pl", name=person["full_name"]), project_id=project_id,
                        actor_id=actor.get("id"), actor_label=actor.get("full_name"))


def remove_supervisor(conn: sqlite3.Connection, project_id: int, person_id: int, actor: dict) -> None:
    require_supervisor(actor, actor_lang(actor))
    if len(supervisors(conn, project_id)) <= 1:
        raise ServiceError(t("err_last_supervisor", actor_lang(actor)))
    name = db.scalar(conn, "SELECT full_name FROM people WHERE id = ?", (person_id,))
    with db.tx(conn):
        conn.execute("DELETE FROM project_supervisors WHERE project_id = ? AND person_id = ?", (project_id, person_id))
        if db.scalar(conn, "SELECT lead_id FROM projects WHERE id = ?", (project_id,)) == person_id:
            conn.execute("UPDATE projects SET lead_id = (SELECT person_id FROM project_supervisors WHERE project_id = ? "
                         "ORDER BY added_at LIMIT 1) WHERE id = ?", (project_id, project_id))
        logbook.add(conn, "status", t("log_supervisor_removed", "pl", name=name), project_id=project_id,
                    actor_id=actor.get("id"), actor_label=actor.get("full_name"))


def default_project_id(conn: sqlite3.Connection) -> int | None:
    return db.scalar(conn, "SELECT id FROM projects WHERE status = 'active' ORDER BY id LIMIT 1")


def create_project(conn: sqlite3.Connection, data: dict, actor: dict) -> int:
    require_supervisor(actor, actor_lang(actor))
    name = (data.get("name") or "").strip()
    if not name:
        raise ServiceError(t("err_name_required", actor_lang(actor)))
    with db.tx(conn):
        pid = db.insert(conn, "projects", {
            "org_id": int(data.get("org_id") or db.scalar(conn, "SELECT MIN(id) FROM organizations")),
            "name": name, "kind": data.get("kind") or "operation", "description": data.get("description") or None,
            "area": data.get("area") or None, "status": data.get("status") or "active",
            "starts_at": data.get("starts_at") or db.ts(), "ends_at": data.get("ends_at") or None,
            "lead_id": int(data["lead_id"]) if data.get("lead_id") else actor.get("id"),
        })
        lead = int(data["lead_id"]) if data.get("lead_id") else actor.get("id")
        for sid in [lead, *[int(x) for x in data.get("supervisor_ids") or []]]:
            if sid:
                conn.execute("INSERT OR IGNORE INTO project_supervisors (project_id, person_id, added_at) "
                             "VALUES (?, ?, ?)", (pid, sid, db.ts()))
        logbook.add(conn, "status", t("log_project_created", "pl", name=name), project_id=pid,
                    actor_id=actor.get("id"), actor_label=actor.get("full_name"))
    return pid


def set_project_status(conn: sqlite3.Connection, project_id: int, status: str, actor: dict) -> None:
    require_supervisor(actor, actor_lang(actor))
    if status not in ("planned", "active", "closed"):
        raise ServiceError("bad status")
    with db.tx(conn):
        values: dict[str, Any] = {"status": status}
        if status == "closed":
            values["ends_at"] = db.ts()
        db.update(conn, "projects", project_id, values)
        logbook.add(conn, "status", t("log_project_status", "pl", status=status), project_id=project_id,
                    actor_id=actor.get("id"), actor_label=actor.get("full_name"))


def add_status_update(conn: sqlite3.Connection, project_id: int, text: str, actor: dict,
                      level: str = "info") -> int:
    if not text.strip():
        raise ServiceError(t("err_text_required", actor_lang(actor)))
    level = level if level in ("info", "warning", "critical") else "info"
    log_id = logbook.add(conn, "status", text, project_id=project_id, actor_id=actor.get("id"),
                         actor_label=actor.get("full_name"), data={"level": level})
    if level != "info":
        notify.send_text(conn, set(notify.supervisor_ids(conn, project_id)) - {actor.get("id")},
                         t("n_status_update", "pl"), text, level=level, link=f"/projects/{project_id}", log_id=log_id)
    return log_id


def add_note(conn: sqlite3.Connection, project_id: int, text: str, actor: dict, channel: str = "note") -> int:
    """Communication log entry (radio, phone, in person, note)."""
    if not text.strip():
        raise ServiceError(t("err_text_required", actor_lang(actor)))
    channel = channel if channel in ("note", "radio", "phone", "in_person", "message") else "note"
    return logbook.add(conn, "comm", text, project_id=project_id, actor_id=actor.get("id"),
                       actor_label=actor.get("full_name"), data={"channel": channel})


# ---------------------------------------------------------------- tasks
def priority(task: dict, now: datetime | None = None) -> float:
    now = now or db.utcnow()
    created = db.parse_ts(task["created_at"]) or now
    wait_min = max(0.0, (now - created).total_seconds() / 60)
    p = (4 * int(task["severity"]) + 2 * (1 if task["vulnerable"] else 0) + min(5.0, wait_min / 15)
         + math.log2(1 + max(0, int(task["people_affected"] or 0))))
    return round(p, 1)


def tasks(conn: sqlite3.Connection, project_id: int | None = None, status: str | None = None,
          assignee_id: int | None = None, open_only: bool = False) -> list[dict]:
    sql = """SELECT x.*, s.name AS skill_name, s.code AS skill_code, p.full_name AS assignee_name,
             st.name AS site_name FROM tasks x LEFT JOIN skills s ON s.id = x.required_skill_id
             LEFT JOIN people p ON p.id = x.assignee_id LEFT JOIN sites st ON st.id = x.site_id WHERE 1=1"""
    params: list[Any] = []
    if project_id:
        sql += " AND x.project_id = ?"
        params.append(project_id)
    if status:
        sql += " AND x.status = ?"
        params.append(status)
    if assignee_id:
        sql += " AND x.assignee_id = ?"
        params.append(assignee_id)
    if open_only:
        sql += " AND x.status NOT IN ('done','cancelled')"
    out = db.rows(conn, sql, params)
    now = db.utcnow()
    for x in out:
        x["priority"] = priority(x, now)
    out.sort(key=lambda x: (x["status"] in ("done", "cancelled"), -x["priority"]))
    return out


def task(conn: sqlite3.Connection, task_id: int) -> dict | None:
    x = db.row(conn, """SELECT x.*, s.name AS skill_name, s.code AS skill_code, p.full_name AS assignee_name,
                        st.name AS site_name FROM tasks x LEFT JOIN skills s ON s.id = x.required_skill_id
                        LEFT JOIN people p ON p.id = x.assignee_id LEFT JOIN sites st ON st.id = x.site_id
                        WHERE x.id = ?""", (task_id,))
    if x:
        x["priority"] = priority(x)
    return x


def create_task(conn: sqlite3.Connection, data: dict, actor: dict) -> int:
    lang = actor_lang(actor)
    if not is_supervisor(actor):
        # volunteers may report a need; it starts unassigned with severity capped at 3
        data = {**data, "severity": min(int(data.get("severity") or 3), 3), "assignee_id": None}
    title = (data.get("title") or "").strip()
    if not title:
        raise ServiceError(t("err_name_required", lang))
    project_id = int(data.get("project_id") or default_project_id(conn) or 0)
    if not db.scalar(conn, "SELECT id FROM projects WHERE id = ?", (project_id,)):
        raise ServiceError("project not found")
    severity = max(1, min(5, int(data.get("severity") or 3)))
    with db.tx(conn):
        tid = db.insert(conn, "tasks", {
            "project_id": project_id, "site_id": int(data["site_id"]) if data.get("site_id") else None,
            "title": title, "description": data.get("description") or None,
            "required_skill_id": int(data["required_skill_id"]) if data.get("required_skill_id") else None,
            "language": data.get("language") or None, "severity": severity,
            "people_affected": max(0, int(data.get("people_affected") or 0)),
            "vulnerable": 1 if data.get("vulnerable") in (True, 1, "1", "on", "true") else 0,
            "due_at": data.get("due_at") or None, "created_by": actor.get("id"),
        })
        logbook.add(conn, "task", t("log_task_created", "pl", id=tid, title=title, sev=severity),
                    project_id=project_id, actor_id=actor.get("id"), actor_label=actor.get("full_name"),
                    data={"task_id": tid})
    return tid


def check_task_assignee(conn: sqlite3.Connection, x: dict, person_id: int) -> list[str]:
    """Hard constraints for a task assignee (codes)."""
    p = db.row(conn, "SELECT * FROM people WHERE id = ?", (person_id,))
    if not p or not p["active"]:
        return ["inactive"]
    v = []
    if p["status"] == "unavailable":
        v.append("unavailable")
    if skill_level(conn, person_id, x.get("required_skill_id")) == 0:
        v.append("no_skill")
    if fatigue(conn, person_id)["level"] == "red":
        v.append("fatigue_red")
    return v


def candidates_for_task(conn: sqlite3.Connection, task_id: int, limit: int = 8) -> list[dict]:
    x = task(conn, task_id)
    if not x:
        raise ServiceError("task not found")
    site_team = db.scalar(conn, "SELECT team_id FROM sites WHERE id = ?", (x["site_id"],)) if x["site_id"] else None
    out = []
    for p in db.rows(conn, "SELECT * FROM people WHERE active = 1 AND role = 'volunteer'"):
        v = check_task_assignee(conn, x, p["id"])
        f = fatigue(conn, p["id"])
        open_tasks = db.scalar(conn, "SELECT COUNT(*) FROM tasks WHERE assignee_id = ? AND status IN "
                                     "('assigned','in_progress')", (p["id"],))
        langs = (p["languages"] or "").split(",")
        lvl = skill_level(conn, p["id"], x["required_skill_id"])
        score = (40 * min(lvl, 3) / 3 + 30 * (1 - f["score"] / 100) + 15 * (1 - min(open_tasks, 3) / 3)
                 + (10 if not x["language"] or x["language"] in langs else 0)
                 + (5 if site_team and p["team_id"] == site_team else 0))
        out.append({"person_id": p["id"], "name": p["full_name"], "role": p["role"], "eligible": not v,
                    "violations": v, "fatigue": f["score"], "open_tasks": open_tasks, "skill_level": lvl,
                    "languages": p["languages"], "status": p["status"], "score": round(score, 1)})
    out.sort(key=lambda c: (not c["eligible"], -c["score"]))
    return out[:limit]


def assign_task(conn: sqlite3.Connection, task_id: int, person_id: int, actor: dict, note: str = "",
                force: bool = False) -> int:
    require_supervisor(actor, actor_lang(actor))
    lang = actor_lang(actor)
    x = task(conn, task_id)
    if not x:
        raise ServiceError("task not found")
    if x["status"] in ("done", "cancelled"):
        raise ServiceError(t("err_task_closed", lang))
    v = check_task_assignee(conn, x, person_id)
    if v and (not force or actor.get("is_ai")):
        raise ServiceError(t("err_constraints", lang, v=", ".join(t("v_" + c, lang) for c in v)))
    name = db.scalar(conn, "SELECT full_name FROM people WHERE id = ?", (person_id,))
    with db.tx(conn):
        conn.execute("UPDATE tasks SET assignee_id = ?, status = 'assigned', updated_at = ? WHERE id = ?",
                     (person_id, db.ts(), task_id))
        text = t("log_task_assigned", "pl", id=task_id, title=x["title"], name=name)
        if note:
            text += f" — {note}"
        if v:
            text += " " + t("log_forced", "pl", v=", ".join(v), reason=note or "-")
        log_id = logbook.add(conn, "task", text, project_id=x["project_id"], actor_id=actor.get("id"),
                             actor_label=actor.get("full_name"), data={"task_id": task_id, "person_id": person_id})
    notify.send(conn, [person_id], "n_task_assigned", level="warning" if x["severity"] >= 4 else "info",
                link="/me", log_id=log_id, title=x["title"], id=task_id)
    if x["assignee_id"] and x["assignee_id"] != person_id:
        notify.send(conn, [x["assignee_id"]], "n_task_unassigned", log_id=log_id, title=x["title"], id=task_id)
    return log_id


def set_task_status(conn: sqlite3.Connection, task_id: int, status: str, actor: dict, note: str = "") -> int:
    lang = actor_lang(actor)
    if status not in ("open", "assigned", "in_progress", "done", "cancelled"):
        raise ServiceError("bad status")
    x = task(conn, task_id)
    if not x:
        raise ServiceError("task not found")
    if not is_supervisor(actor) and x["assignee_id"] != actor.get("id"):
        raise ServiceError(t("err_forbidden", lang))
    with db.tx(conn):
        values: dict[str, Any] = {"status": status, "updated_at": db.ts()}
        if status == "open":
            values["assignee_id"] = None
        db.update(conn, "tasks", task_id, values)
        text = t("log_task_status", "pl", id=task_id, title=x["title"], status=status)
        if note:
            text += f" — {note}"
        log_id = logbook.add(conn, "task", text, project_id=x["project_id"], actor_id=actor.get("id"),
                             actor_label=actor.get("full_name"), data={"task_id": task_id, "status": status})
    if status in ("done", "cancelled") and x["created_by"] and x["created_by"] != actor.get("id"):
        notify.send(conn, [x["created_by"]], "n_task_status", log_id=log_id, title=x["title"], id=task_id,
                    status=status)
    return log_id


# ---------------------------------------------------------------- sites (activated shelters)
def sites(conn: sqlite3.Connection, project_id: int | None = None, open_only: bool = False) -> list[dict]:
    sql = """SELECT s.*, tm.name AS team_name, p.full_name AS manager_name, pr.name AS project_name,
             sh.availability AS psp_availability FROM sites s
             LEFT JOIN teams tm ON tm.id = s.team_id LEFT JOIN people p ON p.id = s.manager_id
             JOIN projects pr ON pr.id = s.project_id LEFT JOIN shelters sh ON sh.id = s.shelter_id WHERE 1=1"""
    params: list[Any] = []
    if project_id:
        sql += " AND s.project_id = ?"
        params.append(project_id)
    if open_only:
        sql += " AND s.status != 'closed'"
    out = db.rows(conn, sql + " ORDER BY s.name", params)
    for s in out:
        s["fill_pct"] = round(100 * s["occupancy"] / s["capacity"]) if s["capacity"] else 0
    return out


def site(conn: sqlite3.Connection, site_id: int) -> dict | None:
    out = sites(conn)
    return next((s for s in out if s["id"] == site_id), None)


def activate_shelter(conn: sqlite3.Connection, project_id: int, shelter_id: str | None, actor: dict, *,
                     capacity: int, name: str | None = None, team_id: int | None = None,
                     manager_id: int | None = None, address: str | None = None, lat: float | None = None,
                     lon: float | None = None, power: str = "grid") -> int:
    """Attach a PSP refuge point (or an ad-hoc place) to a project as an operating site.
    PSP data has no capacity, so the manager states it here."""
    require_supervisor(actor, actor_lang(actor))
    lang = actor_lang(actor)
    capacity = int(capacity)
    if capacity <= 0:
        raise ServiceError(t("err_capacity", lang))
    if not db.scalar(conn, "SELECT id FROM projects WHERE id = ?", (project_id,)):
        raise ServiceError("project not found")
    if shelter_id:
        sh = db.row(conn, "SELECT * FROM shelters WHERE id = ?", (shelter_id,))
        if not sh:
            raise ServiceError(t("err_shelter_unknown", lang, id=shelter_id))
        if db.scalar(conn, "SELECT id FROM sites WHERE shelter_id = ? AND project_id = ? AND status != 'closed'",
                     (shelter_id, project_id)):
            raise ServiceError(t("err_shelter_active", lang))
        address = address or sh["address"]
        lat, lon = sh["lat"], sh["lon"]
        name = name or f"{sh['address']} ({shelter_id})"
    if not name:
        raise ServiceError(t("err_name_required", lang))
    with db.tx(conn):
        sid = db.insert(conn, "sites", {"project_id": project_id, "shelter_id": shelter_id, "name": name,
                                        "address": address, "lat": lat, "lon": lon, "capacity": capacity,
                                        "team_id": team_id, "manager_id": manager_id, "power": power})
        log_id = logbook.add(conn, "shelter", t("log_site_opened", "pl", name=name, cap=capacity,
                                                psp=shelter_id or "-"),
                             project_id=project_id, actor_id=actor.get("id"), actor_label=actor.get("full_name"),
                             data={"site_id": sid, "shelter_id": shelter_id})
        if team_id:
            conn.execute("INSERT OR IGNORE INTO project_teams(project_id, team_id) VALUES (?, ?)",
                         (project_id, team_id))
    recipients = set(notify.supervisor_ids(conn, project_id))
    if manager_id:
        recipients.add(manager_id)
    if team_id:
        recipients |= {r["id"] for r in db.rows(conn, "SELECT id FROM people WHERE team_id = ? AND active = 1",
                                                (team_id,))}
    notify.send(conn, recipients - {actor.get("id")}, "n_site_opened", link="/map", log_id=log_id, name=name)
    return sid


def update_site(conn: sqlite3.Connection, site_id: int, data: dict, actor: dict) -> None:
    require_supervisor(actor, actor_lang(actor))
    allowed = {"name", "capacity", "team_id", "manager_id", "power", "heating", "status"}
    values = {k: v for k, v in data.items() if k in allowed}
    if "capacity" in values and int(values["capacity"]) <= 0:
        raise ServiceError(t("err_capacity", actor_lang(actor)))
    if not values:
        return
    s = db.row(conn, "SELECT * FROM sites WHERE id = ?", (site_id,))
    with db.tx(conn):
        db.update(conn, "sites", site_id, values)
        logbook.add(conn, "shelter", t("log_site_updated", "pl", name=s["name"],
                                       fields=", ".join(f"{k}={v}" for k, v in sorted(values.items()))),
                    project_id=s["project_id"], actor_id=actor.get("id"), actor_label=actor.get("full_name"))


def record_occupancy(conn: sqlite3.Connection, site_id: int, occupancy: int, actor: dict, *,
                     vulnerable: int | None = None, note: str = "") -> int:
    """Our own occupancy report for a site (PSP data has none). Anyone on the team can report."""
    lang = actor_lang(actor)
    s = db.row(conn, "SELECT * FROM sites WHERE id = ?", (site_id,))
    if not s:
        raise ServiceError("site not found")
    occupancy = int(occupancy)
    vulnerable = s["vulnerable"] if vulnerable is None else int(vulnerable)
    if occupancy < 0 or vulnerable < 0 or vulnerable > occupancy:
        raise ServiceError(t("err_occupancy", lang))
    status = s["status"]
    if status != "closed":
        status = "full" if occupancy >= s["capacity"] else "open"
    with db.tx(conn):
        conn.execute("UPDATE sites SET occupancy = ?, vulnerable = ?, status = ? WHERE id = ?",
                     (occupancy, vulnerable, status, site_id))
        log_id = logbook.add(conn, "shelter", t("log_occupancy", "pl", name=s["name"], occ=occupancy,
                                                cap=s["capacity"], vul=vulnerable) + (f" — {note}" if note else ""),
                             project_id=s["project_id"], actor_id=actor.get("id"), actor_label=actor.get("full_name"),
                             data={"site_id": site_id, "occupancy": occupancy, "vulnerable": vulnerable})
        db.insert(conn, "occupancy_reports", {"site_id": site_id, "occupancy": occupancy, "vulnerable": vulnerable,
                                              "reporter_id": actor.get("id"), "note": note or None, "log_id": log_id})
    if occupancy >= 0.9 * s["capacity"]:
        notify.send(conn, set(notify.supervisor_ids(conn, s.get("project_id"))) | ({s["manager_id"]} if s["manager_id"] else set()),
                    "n_site_near_full", level="warning", link="/map", log_id=log_id, name=s["name"],
                    occ=occupancy, cap=s["capacity"])
    return log_id


def occupancy_history(conn: sqlite3.Connection, site_id: int, limit: int = 20) -> list[dict]:
    return db.rows(conn, """SELECT o.*, p.full_name AS reporter FROM occupancy_reports o
                            LEFT JOIN people p ON p.id = o.reporter_id WHERE site_id = ? ORDER BY o.id DESC LIMIT ?""",
                   (site_id, limit))
