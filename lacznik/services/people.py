"""People, organization tree, skills, certificates and trainings.

Trust rules (enforced here, not in the UI):
- Only a supervisor can grant skills, verify certificates or mark training results.
- These three actions are human-only: an AI actor (autopilot, agents) is refused.
- Special-category data (blood type, allergies) and contact data are never part of
  `redact()` output, which is the only person view AI tools receive.
"""
from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

from .. import db, logbook
from ..i18n import local, t
from . import ServiceError, notify

ROLES = ("supervisor", "volunteer")   # two roles only: supervisor = full access
SYSTEM_ACTOR = {"id": None, "role": "supervisor", "full_name": "Łącznik autopilot", "is_ai": True, "ui_lang": "pl"}

PERSONAL_FIELDS = ("full_name", "phone", "email", "address", "emergency_name", "emergency_phone",
                   "driving_license", "blood_type", "allergies", "languages", "notes")


# ---------------------------------------------------------------- authorization
def is_supervisor(actor: dict | None) -> bool:
    return bool(actor) and actor.get("role") == "supervisor"


def require_supervisor(actor: dict | None, lang: str = "pl") -> None:
    if not is_supervisor(actor):
        raise ServiceError(t("err_forbidden", lang))


def require_human_supervisor(actor: dict | None, lang: str = "pl") -> None:
    require_supervisor(actor, lang)
    if actor.get("is_ai"):
        raise ServiceError(t("err_human_only", lang))


def actor_lang(actor: dict | None) -> str:
    return (actor or {}).get("ui_lang") or "pl"


# ---------------------------------------------------------------- people
def get_person(conn: sqlite3.Connection, person_id: int) -> dict | None:
    return db.row(conn, """SELECT p.*, tm.name AS team_name, o.name AS org_name FROM people p
                           LEFT JOIN teams tm ON tm.id = p.team_id
                           JOIN organizations o ON o.id = p.org_id WHERE p.id = ?""", (person_id,))


def list_people(conn: sqlite3.Connection, *, role: str | None = None, team_id: int | None = None,
                skill_code: str | None = None, status: str | None = None, query: str | None = None,
                active_only: bool = True) -> list[dict]:
    sql = """SELECT p.*, tm.name AS team_name FROM people p LEFT JOIN teams tm ON tm.id = p.team_id WHERE 1=1"""
    params: list[Any] = []
    if active_only:
        sql += " AND p.active = 1"
    if role:
        sql += " AND p.role = ?"
        params.append(role)
    if team_id:
        sql += " AND p.team_id = ?"
        params.append(team_id)
    if status:
        sql += " AND p.status = ?"
        params.append(status)
    if query:
        sql += " AND p.full_name LIKE ?"
        params.append(f"%{query}%")
    if skill_code:
        sql += """ AND p.id IN (SELECT ps.person_id FROM person_skills ps JOIN skills s ON s.id = ps.skill_id
                   WHERE s.code = ? AND (ps.expires_at IS NULL OR ps.expires_at > ?))"""
        params += [skill_code, db.ts()]
    sql += " ORDER BY p.role, p.full_name"
    people = db.rows(conn, sql, params)
    skills_by_person: dict[int, list[dict]] = {}
    for s in valid_skills_all(conn):
        skills_by_person.setdefault(s["person_id"], []).append(s)
    for p in people:
        p["skills"] = skills_by_person.get(p["id"], [])
    return people


def redact(person: dict, skills: list[dict] | None = None) -> dict:
    """The only person view given to AI models: no contact, address or health data."""
    out = {
        "id": person["id"], "name": person["full_name"], "role": person["role"],
        "team": person.get("team_name"), "team_id": person.get("team_id"),
        "languages": person.get("languages", ""), "driving_license": person.get("driving_license") or "",
        "status": person.get("status"),
    }
    sk = skills if skills is not None else person.get("skills")
    if sk is not None:
        out["skills"] = [f"{s['code']}:L{s['level']}" for s in sk]
    return out


def create_person(conn: sqlite3.Connection, data: dict, actor: dict) -> int:
    require_human_supervisor(actor, actor_lang(actor))
    if not (data.get("full_name") or "").strip():
        raise ServiceError(t("err_name_required", actor_lang(actor)))
    role = data.get("role", "volunteer")
    if role not in ROLES:
        raise ServiceError(t("err_forbidden", actor_lang(actor)))
    values = {k: (data.get(k) or None) for k in PERSONAL_FIELDS}
    values["full_name"] = data["full_name"].strip()
    values["languages"] = normalize_langs(data.get("languages") or "pl")
    values.update({
        "org_id": int(data.get("org_id") or db.scalar(conn, "SELECT MIN(id) FROM organizations")),
        "team_id": int(data["team_id"]) if data.get("team_id") else None,
        "role": role, "ui_lang": data.get("ui_lang") or "pl",
        "pin_hash": db.hash_pin(str(data.get("pin") or "1234")),
    })
    with db.tx(conn):
        pid = db.insert(conn, "people", values)
        logbook.add(conn, "people", t("log_person_added", "pl", name=values["full_name"], role=role),
                    actor_id=actor.get("id"), actor_label=actor.get("full_name"))
    return pid


def update_person(conn: sqlite3.Connection, person_id: int, data: dict, actor: dict) -> None:
    own = actor.get("id") == person_id
    if not own:
        require_human_supervisor(actor, actor_lang(actor))
    allowed = set(PERSONAL_FIELDS) | {"ui_lang"}
    if is_supervisor(actor) and not actor.get("is_ai"):
        allowed |= {"team_id", "role", "active"}
    values = {k: (v if v != "" else None) for k, v in data.items() if k in allowed}
    if "languages" in values:
        values["languages"] = normalize_langs(values["languages"] or "pl")
    if "role" in values and values["role"] not in ROLES:
        raise ServiceError(t("err_forbidden", actor_lang(actor)))
    if "full_name" in values and not values["full_name"]:
        raise ServiceError(t("err_name_required", actor_lang(actor)))
    if not values:
        return
    with db.tx(conn):
        db.update(conn, "people", person_id, values)
        logbook.add(conn, "people", t("log_person_updated", "pl", name=db.scalar(
            conn, "SELECT full_name FROM people WHERE id = ?", (person_id,)), fields=", ".join(sorted(values))),
            actor_id=actor.get("id"), actor_label=actor.get("full_name"))


def normalize_langs(value: str) -> str:
    parts = [p.strip().lower() for p in str(value).replace(";", ",").split(",") if p.strip()]
    seen: list[str] = []
    for p in parts:
        if p not in seen:
            seen.append(p)
    return ",".join(seen) or "pl"


def set_status(conn: sqlite3.Connection, person_id: int, status: str, actor: dict) -> None:
    if status not in ("available", "on_shift", "off", "unavailable"):
        raise ServiceError("bad status")
    if actor.get("id") != person_id:
        require_supervisor(actor, actor_lang(actor))
    with db.tx(conn):
        conn.execute("UPDATE people SET status = ? WHERE id = ?", (status, person_id))


def set_self_fatigue(conn: sqlite3.Connection, person_id: int, level: int, actor: dict) -> int:
    if actor.get("id") != person_id:
        require_supervisor(actor, actor_lang(actor))
    level = int(level)
    if not 1 <= level <= 5:
        raise ServiceError("fatigue must be 1-5")
    with db.tx(conn):
        conn.execute("UPDATE people SET self_fatigue = ?, self_fatigue_at = ? WHERE id = ?",
                     (level, db.ts(), person_id))
        name = db.scalar(conn, "SELECT full_name FROM people WHERE id = ?", (person_id,))
        log_id = logbook.add(conn, "people", t("log_self_fatigue", "pl", name=name, level=level),
                             actor_id=actor.get("id"), actor_label=actor.get("full_name"))
    if level >= 4:
        notify.send(conn, notify.supervisor_ids(conn), "n_self_fatigue", level="warning", link=f"/people/{person_id}",
                    log_id=log_id, name=name, level_num=level)
    return log_id


# ---------------------------------------------------------------- skills
def skills(conn: sqlite3.Connection) -> list[dict]:
    return db.rows(conn, "SELECT * FROM skills ORDER BY category, name")


def skill_by_code(conn: sqlite3.Connection, code: str) -> dict | None:
    return db.row(conn, "SELECT * FROM skills WHERE code = ?", (code,))


def valid_skills_all(conn: sqlite3.Connection) -> list[dict]:
    return db.rows(conn, """SELECT ps.*, s.code, s.name FROM person_skills ps JOIN skills s ON s.id = ps.skill_id
                            WHERE ps.expires_at IS NULL OR ps.expires_at > ?""", (db.ts(),))


def person_skills(conn: sqlite3.Connection, person_id: int, include_expired: bool = True) -> list[dict]:
    out = db.rows(conn, """SELECT ps.*, s.code, s.name, s.category, g.full_name AS granted_by_name
                           FROM person_skills ps JOIN skills s ON s.id = ps.skill_id
                           LEFT JOIN people g ON g.id = ps.granted_by
                           WHERE ps.person_id = ? ORDER BY s.name""", (person_id,))
    now = db.ts()
    for s in out:
        s["valid"] = not s["expires_at"] or s["expires_at"] > now
    return out if include_expired else [s for s in out if s["valid"]]


def skill_level(conn: sqlite3.Connection, person_id: int, skill_id: int | None, at: str | None = None) -> int:
    """Valid level of a skill at time `at` (default now); 0 if missing or expired."""
    if not skill_id:
        return 3  # no requirement
    at = at or db.ts()
    lvl = db.scalar(conn, """SELECT level FROM person_skills WHERE person_id = ? AND skill_id = ?
                             AND (expires_at IS NULL OR expires_at > ?)""", (person_id, skill_id, at))
    return int(lvl or 0)


def grant_skill(conn: sqlite3.Connection, person_id: int, skill_id: int, actor: dict, *, level: int = 1,
                source: str = "staff", source_id: int | None = None, expires_at: str | None = None) -> int:
    require_human_supervisor(actor, actor_lang(actor))
    level = max(1, min(3, int(level)))
    with db.tx(conn):
        existing = db.row(conn, "SELECT * FROM person_skills WHERE person_id = ? AND skill_id = ?",
                          (person_id, skill_id))
        values = {"level": level, "source": source, "source_id": source_id, "granted_by": actor.get("id"),
                  "granted_at": db.ts(), "expires_at": expires_at}
        if existing:
            if existing["level"] > level and (not existing["expires_at"] or existing["expires_at"] > db.ts()):
                values["level"] = existing["level"]  # never downgrade a valid higher level
            db.update(conn, "person_skills", existing["id"], values)
            ps_id = existing["id"]
        else:
            ps_id = db.insert(conn, "person_skills", {"person_id": person_id, "skill_id": skill_id, **values})
        name = db.scalar(conn, "SELECT full_name FROM people WHERE id = ?", (person_id,))
        skill = db.scalar(conn, "SELECT name FROM skills WHERE id = ?", (skill_id,))
        logbook.add(conn, "training", t("log_skill_granted", "pl", name=name, skill=skill, level=values["level"],
                                        source=source), actor_id=actor.get("id"), actor_label=actor.get("full_name"))
    return ps_id


def revoke_skill(conn: sqlite3.Connection, person_id: int, skill_id: int, actor: dict) -> None:
    require_human_supervisor(actor, actor_lang(actor))
    with db.tx(conn):
        conn.execute("DELETE FROM person_skills WHERE person_id = ? AND skill_id = ?", (person_id, skill_id))
        name = db.scalar(conn, "SELECT full_name FROM people WHERE id = ?", (person_id,))
        skill = db.scalar(conn, "SELECT name FROM skills WHERE id = ?", (skill_id,))
        logbook.add(conn, "training", t("log_skill_revoked", "pl", name=name, skill=skill),
                    actor_id=actor.get("id"), actor_label=actor.get("full_name"))


# ---------------------------------------------------------------- certificates
def certificates(conn: sqlite3.Connection, person_id: int | None = None, status: str | None = None) -> list[dict]:
    sql = """SELECT c.*, p.full_name, s.name AS skill_name, v.full_name AS verified_by_name
             FROM certificates c JOIN people p ON p.id = c.person_id
             LEFT JOIN skills s ON s.id = c.skill_id LEFT JOIN people v ON v.id = c.verified_by WHERE 1=1"""
    params: list[Any] = []
    if person_id:
        sql += " AND c.person_id = ?"
        params.append(person_id)
    if status:
        sql += " AND c.status = ?"
        params.append(status)
    return db.rows(conn, sql + " ORDER BY c.status = 'pending' DESC, c.expires_on", params)


def add_certificate(conn: sqlite3.Connection, person_id: int, data: dict, actor: dict) -> int:
    if actor.get("id") != person_id:
        require_supervisor(actor, actor_lang(actor))
    if not (data.get("name") or "").strip():
        raise ServiceError(t("err_name_required", actor_lang(actor)))
    with db.tx(conn):
        cid = db.insert(conn, "certificates", {
            "person_id": person_id, "name": data["name"].strip(), "issuer": data.get("issuer") or None,
            "number": data.get("number") or None, "issued_on": data.get("issued_on") or None,
            "expires_on": data.get("expires_on") or None,
            "skill_id": int(data["skill_id"]) if data.get("skill_id") else None, "note": data.get("note") or None,
        })
        name = db.scalar(conn, "SELECT full_name FROM people WHERE id = ?", (person_id,))
        log_id = logbook.add(conn, "training", t("log_cert_added", "pl", name=name, cert=data["name"].strip()),
                             actor_id=actor.get("id"), actor_label=actor.get("full_name"))
    notify.send(conn, notify.supervisor_ids(conn), "n_cert_pending", link=f"/people/{person_id}", log_id=log_id,
                name=name, cert=data["name"].strip())
    return cid


def verify_certificate(conn: sqlite3.Connection, cert_id: int, approve: bool, actor: dict, note: str = "") -> None:
    """Staff validates a certificate. Approving a certificate linked to a skill grants that skill,
    valid until the certificate's expiry date."""
    require_human_supervisor(actor, actor_lang(actor))
    cert = db.row(conn, "SELECT * FROM certificates WHERE id = ?", (cert_id,))
    if not cert:
        raise ServiceError("certificate not found")
    if cert["person_id"] == actor.get("id"):
        raise ServiceError(t("err_self_verify", actor_lang(actor)))
    with db.tx(conn):
        db.update(conn, "certificates", cert_id, {
            "status": "verified" if approve else "rejected", "verified_by": actor.get("id"),
            "verified_at": db.ts(), "note": note or cert["note"],
        })
        name = db.scalar(conn, "SELECT full_name FROM people WHERE id = ?", (cert["person_id"],))
        log_id = logbook.add(conn, "training", t("log_cert_verified" if approve else "log_cert_rejected", "pl",
                                                 name=name, cert=cert["name"]),
                             actor_id=actor.get("id"), actor_label=actor.get("full_name"))
        if approve and cert["skill_id"]:
            expires = (cert["expires_on"] + " 23:59:59") if cert["expires_on"] else None
            grant_skill(conn, cert["person_id"], cert["skill_id"], actor, level=2, source="certificate",
                        source_id=cert_id, expires_at=expires)
    notify.send(conn, [cert["person_id"]], "n_cert_verified" if approve else "n_cert_rejected",
                log_id=log_id, cert=cert["name"])


# ---------------------------------------------------------------- trainings
def trainings(conn: sqlite3.Connection, upcoming_only: bool = False) -> list[dict]:
    sql = """SELECT tr.*, s.name AS skill_name, i.full_name AS instructor_name,
             (SELECT COUNT(*) FROM training_enrollments e WHERE e.training_id = tr.id) AS enrolled,
             (SELECT COUNT(*) FROM training_enrollments e WHERE e.training_id = tr.id AND e.status = 'passed') AS passed
             FROM trainings tr LEFT JOIN skills s ON s.id = tr.skill_id LEFT JOIN people i ON i.id = tr.instructor_id"""
    if upcoming_only:
        sql += " WHERE tr.status = 'planned'"
    return db.rows(conn, sql + " ORDER BY tr.status = 'planned' DESC, tr.starts_at")


def training(conn: sqlite3.Connection, training_id: int) -> dict | None:
    tr = db.row(conn, """SELECT tr.*, s.name AS skill_name, i.full_name AS instructor_name FROM trainings tr
                         LEFT JOIN skills s ON s.id = tr.skill_id LEFT JOIN people i ON i.id = tr.instructor_id
                         WHERE tr.id = ?""", (training_id,))
    if tr:
        tr["enrollments"] = db.rows(conn, """SELECT e.*, p.full_name, p.role, m.full_name AS marked_by_name
                                             FROM training_enrollments e JOIN people p ON p.id = e.person_id
                                             LEFT JOIN people m ON m.id = e.marked_by
                                             WHERE e.training_id = ? ORDER BY p.full_name""", (training_id,))
    return tr


def create_training(conn: sqlite3.Connection, data: dict, actor: dict) -> int:
    require_supervisor(actor, actor_lang(actor))
    title = (data.get("title") or "").strip()
    if not title:
        raise ServiceError(t("err_name_required", actor_lang(actor)))
    with db.tx(conn):
        tid = db.insert(conn, "trainings", {
            "title": title, "description": data.get("description") or None,
            "skill_id": int(data["skill_id"]) if data.get("skill_id") else None,
            "skill_level": max(1, min(3, int(data.get("skill_level") or 1))),
            "validity_days": int(data["validity_days"]) if data.get("validity_days") else None,
            "instructor_id": int(data["instructor_id"]) if data.get("instructor_id") else None,
            "starts_at": data.get("starts_at") or None, "duration_h": float(data.get("duration_h") or 1),
            "location": data.get("location") or None,
            "capacity": int(data["capacity"]) if data.get("capacity") else None,
            "created_by": actor.get("id"),
        })
        logbook.add(conn, "training", t("log_training_created", "pl", title=title),
                    actor_id=actor.get("id"), actor_label=actor.get("full_name"))
    return tid


def enroll(conn: sqlite3.Connection, training_id: int, person_id: int, actor: dict) -> None:
    if actor.get("id") != person_id:
        require_supervisor(actor, actor_lang(actor))
    tr = db.row(conn, "SELECT * FROM trainings WHERE id = ?", (training_id,))
    if not tr or tr["status"] != "planned":
        raise ServiceError(t("err_training_closed", actor_lang(actor)))
    count = db.scalar(conn, "SELECT COUNT(*) FROM training_enrollments WHERE training_id = ?", (training_id,))
    if tr["capacity"] and count >= tr["capacity"]:
        raise ServiceError(t("err_training_full", actor_lang(actor)))
    with db.tx(conn):
        conn.execute("INSERT OR IGNORE INTO training_enrollments(training_id, person_id) VALUES (?, ?)",
                     (training_id, person_id))
    notify.send(conn, [person_id], "n_enrolled", link=f"/trainings/{training_id}", title=tr["title"],
                when=local(tr["starts_at"]) if tr["starts_at"] else "-")


def mark_result(conn: sqlite3.Connection, training_id: int, person_id: int, status: str, actor: dict) -> None:
    """Staff marks a participant. 'passed' grants the training's skill (with expiry if set)."""
    require_human_supervisor(actor, actor_lang(actor))
    if status not in ("passed", "failed", "absent", "enrolled"):
        raise ServiceError("bad status")
    tr = db.row(conn, "SELECT * FROM trainings WHERE id = ?", (training_id,))
    if not tr:
        raise ServiceError("training not found")
    with db.tx(conn):
        conn.execute("INSERT OR IGNORE INTO training_enrollments(training_id, person_id) VALUES (?, ?)",
                     (training_id, person_id))
        conn.execute("""UPDATE training_enrollments SET status = ?, marked_by = ?, marked_at = ?
                        WHERE training_id = ? AND person_id = ?""",
                     (status, actor.get("id"), db.ts(), training_id, person_id))
        name = db.scalar(conn, "SELECT full_name FROM people WHERE id = ?", (person_id,))
        log_id = logbook.add(conn, "training", t("log_training_result", "pl", name=name, title=tr["title"],
                                                 status=status), actor_id=actor.get("id"),
                             actor_label=actor.get("full_name"))
        if status == "passed" and tr["skill_id"]:
            expires = db.ts(db.utcnow() + timedelta(days=tr["validity_days"])) if tr["validity_days"] else None
            grant_skill(conn, person_id, tr["skill_id"], actor, level=tr["skill_level"], source="training",
                        source_id=training_id, expires_at=expires)
    if status == "passed":
        notify.send(conn, [person_id], "n_training_passed", log_id=log_id, title=tr["title"])


def close_training(conn: sqlite3.Connection, training_id: int, actor: dict) -> None:
    require_supervisor(actor, actor_lang(actor))
    with db.tx(conn):
        conn.execute("UPDATE trainings SET status = 'done' WHERE id = ?", (training_id,))


# ---------------------------------------------------------------- organization tree
def org_tree(conn: sqlite3.Connection) -> list[dict]:
    orgs = db.rows(conn, "SELECT * FROM organizations ORDER BY id")
    clusters = db.rows(conn, """SELECT c.*, p.full_name AS lead_name FROM clusters c
                                LEFT JOIN people p ON p.id = c.lead_id ORDER BY c.name""")
    teams = db.rows(conn, """SELECT tm.*, p.full_name AS leader_name,
                             (SELECT COUNT(*) FROM people x WHERE x.team_id = tm.id AND x.active = 1) AS members
                             FROM teams tm LEFT JOIN people p ON p.id = tm.leader_id ORDER BY tm.name""")
    for c in clusters:
        c["teams"] = [tm for tm in teams if tm["cluster_id"] == c["id"]]
    for o in orgs:
        o["clusters"] = [c for c in clusters if c["org_id"] == o["id"]]
        o["children"] = [x["id"] for x in orgs if x["parent_id"] == o["id"]]
    return orgs


def teams(conn: sqlite3.Connection) -> list[dict]:
    return db.rows(conn, """SELECT tm.*, c.name AS cluster_name, p.full_name AS leader_name FROM teams tm
                            JOIN clusters c ON c.id = tm.cluster_id LEFT JOIN people p ON p.id = tm.leader_id
                            ORDER BY c.name, tm.name""")


def create_team(conn: sqlite3.Connection, cluster_id: int, name: str, leader_id: int | None, actor: dict) -> int:
    require_human_supervisor(actor, actor_lang(actor))
    if not name.strip():
        raise ServiceError(t("err_name_required", actor_lang(actor)))
    with db.tx(conn):
        tid = db.insert(conn, "teams", {"cluster_id": cluster_id, "name": name.strip(), "leader_id": leader_id})
        logbook.add(conn, "people", t("log_team_created", "pl", name=name.strip()),
                    actor_id=actor.get("id"), actor_label=actor.get("full_name"))
    return tid


def create_cluster(conn: sqlite3.Connection, org_id: int, name: str, sector: str, lead_id: int | None,
                   actor: dict) -> int:
    require_human_supervisor(actor, actor_lang(actor))
    if not name.strip():
        raise ServiceError(t("err_name_required", actor_lang(actor)))
    with db.tx(conn):
        return db.insert(conn, "clusters", {"org_id": org_id, "name": name.strip(), "sector": sector or "other",
                                            "lead_id": lead_id})


def team_leader_ids(conn: sqlite3.Connection, team_id: int | None) -> list[int]:
    if not team_id:
        return []
    lid = db.scalar(conn, "SELECT leader_id FROM teams WHERE id = ?", (team_id,))
    return [lid] if lid else []
