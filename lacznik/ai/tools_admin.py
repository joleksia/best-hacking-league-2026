"""Supervisor tools: everything a supervisor can do in the UI, available to the agents in chat or the IDE.

Two kinds of write tools live here:

* planning tools (create a shift, enrol people in a training, ...): the agents may also use them
  on their own, like the tools in tools.py;
* **on-behalf tools** (`on_behalf=True`): they record something only a person can know or decide
  (a new person joins, a skill or certificate is accepted, someone passed a training or went home,
  a delivery arrived, a task is done, an incident is closed). The code guard allows them only when
  a supervisor asked for it in the chat or the IDE (never the autopilot), the verifier sees the
  supervisor's request, and they run in that supervisor's name ("Ewa Zielińska (przez asystenta
  AI, propozycja #12)").

Health data (blood type, allergies) is never accepted here: it is entered in the person's form.
Contact details a supervisor gives for onboarding are stored, but tool results never echo them.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from .. import db, logbook
from ..i18n import local, t
from ..services import fatigue as fat
from ..services import inventory as inv
from ..services import people as ppl
from ..services import projects as prj
from .tools import ToolContext, _int, _name, _person_brief, _w, tool

CONTACT_FIELDS = ("phone", "email", "address", "emergency_name", "emergency_phone")
PERSON_FIELDS = ("full_name", "languages", "driving_license", *CONTACT_FIELDS)
HEALTH_WORDS = ("blood", "allerg", "krew", "alerg", "health", "zdrow", "medical_condition")


def _loc(conn, value: Any) -> tuple[str, int]:
    kind, _, lid = str(value or "").partition(":")
    if kind not in ("warehouse", "site") or not lid.strip().isdigit():
        raise ValueError(f"location must look like 'warehouse:1' or 'site:2', got {value!r}")
    table = "warehouses" if kind == "warehouse" else "sites"
    if not db.scalar(conn, f"SELECT id FROM {table} WHERE id = ?", (int(lid),)):
        raise ValueError(f"{value} does not exist")
    return kind, int(lid)


def _person_exists(ctx: ToolContext, a: dict, key: str = "person_id") -> list[str]:
    pid = _int(a.get(key), key)
    return [] if db.scalar(ctx.conn, "SELECT id FROM people WHERE id = ?", (pid,)) else [f"person {pid} does not exist"]


def _health_keys(a: dict) -> list[str]:
    bad = [k for k in a if any(w in k.lower() for w in HEALTH_WORDS)]
    return [t("err_health_via_ai", "pl") + f" ({', '.join(bad)})"] if bad else []


def _team_id(conn, a: dict) -> int | None:
    if a.get("team_id"):
        return int(a["team_id"])
    if a.get("team"):
        return db.scalar(conn, "SELECT id FROM teams WHERE lower(name) = lower(?)", (str(a["team"]).strip(),))
    return None


# ================================================================ read tools
@tool(name="catalog", domains=("all",), kind="read",
      description="Ids and names you need for other tools: teams (with cluster), skill codes, items (unit, category), "
                  "warehouses, open sites, active trainings.",
      params={}, required=())
def _catalog(ctx: ToolContext, a: dict) -> Any:
    return {"teams": [{"id": x["id"], "name": x["name"], "cluster": x.get("cluster_name")} for x in ppl.teams(ctx.conn)],
            "skills": [{"code": s["code"], "name": s["name"]} for s in ppl.skills(ctx.conn)],
            "items": [{"id": i["id"], "name": i["name"], "unit": i["unit"], "category": i["category"]}
                      for i in inv.items(ctx.conn)],
            "warehouses": [{"location": f"warehouse:{w['id']}", "name": w["name"]} for w in inv.warehouses(ctx.conn)],
            "sites": [{"location": f"site:{s['id']}", "id": s["id"], "name": s["name"], "status": s["status"]}
                      for s in prj.sites(ctx.conn, ctx.project_id)],
            "trainings": [{"id": x["id"], "title": x["title"], "status": x["status"], "starts": local(x["starts_at"])}
                          for x in ppl.trainings(ctx.conn) if x["status"] != "closed"][:20]}


@tool(name="pending_certificates", domains=("people",), kind="read",
      description="Certificates waiting for a supervisor's verification (id, person, title, linked skill).",
      params={}, required=())
def _pending_certs(ctx: ToolContext, a: dict) -> Any:
    return [{"certificate_id": c["id"], "person_id": c["person_id"], "person": c.get("full_name"),
             "title": c.get("name"), "issuer": c.get("issuer"), "skill": c.get("skill_name"), "expires": c.get("expires_on")}
            for c in ppl.certificates(ctx.conn, status="pending")]


@tool(name="reservations_list", domains=("logistics",), kind="read",
      description="Active stock reservations (id, item, quantity, from, to, priority, needed by).",
      params={}, required=())
def _reservations(ctx: ToolContext, a: dict) -> Any:
    return [{"reservation_id": r["id"], "item": r.get("item_name"), "qty": r["qty"], "unit": r.get("unit"),
             "from": r.get("warehouse_name"), "to": r.get("site_name"), "priority": r.get("priority"),
             "needed_by": local(r["needed_by"]) if r.get("needed_by") else None}
            for r in inv.reservations(ctx.conn, "active")]


@tool(name="stock_lots", domains=("logistics",), kind="read",
      description="Stock lots at one location with ids and expiry dates (needed to dispose of an expired lot).",
      params={"location": {"type": "string", "description": "e.g. 'warehouse:1' or 'site:2'"}}, required=("location",))
def _stock_lots(ctx: ToolContext, a: dict) -> Any:
    kind, lid = _loc(ctx.conn, a["location"])
    today = inv.today()
    return [{"lot_id": x["id"], "item": x.get("item_name"), "qty": x["qty"], "unit": x.get("unit"),
             "expires_on": x.get("expires_on"), "expired": bool(x.get("expires_on") and x["expires_on"] < today)}
            for x in inv.lots(ctx.conn, kind, lid)]


# ================================================================ people (onboarding and records)
def _g_create_person(ctx: ToolContext, a: dict) -> list[str]:
    v = _health_keys(a)
    if not (a.get("full_name") or "").strip():
        v.append(t("err_name_required", ctx.lang))
    if (a.get("role") or "volunteer") not in ppl.ROLES:
        v.append("role must be supervisor or volunteer")
    if (a.get("team") or a.get("team_id")) and not _team_id(ctx.conn, a):
        v.append(f"unknown team {a.get('team') or a.get('team_id')}")
    for s in a.get("skills") or []:
        if not isinstance(s, dict) or not ppl.skill_by_code(ctx.conn, str(s.get("code", ""))):
            v.append(f"unknown skill {s}")
        elif not 1 <= int(s.get("level") or 1) <= 3:
            v.append("skill level must be 1-3")
    name = (a.get("full_name") or "").strip()
    if name and db.scalar(ctx.conn, "SELECT id FROM people WHERE lower(full_name) = lower(?) AND active = 1", (name,)):
        v.append(f"an active person named {name} already exists: update them instead")
    return v


def _a_create_person(ctx: ToolContext, a: dict, actor: dict) -> Any:
    data = {k: a.get(k) for k in PERSON_FIELDS if a.get(k)}
    data.update({"role": a.get("role") or "volunteer", "team_id": _team_id(ctx.conn, a)})
    pid = ppl.create_person(ctx.conn, data, actor)
    for s in a.get("skills") or []:
        skill = ppl.skill_by_code(ctx.conn, s["code"])
        ppl.grant_skill(ctx.conn, pid, skill["id"], actor, level=int(s.get("level") or 1), source="staff")
    if a.get("status") in ("available", "unavailable"):
        ppl.set_status(ctx.conn, pid, a["status"], actor)
    return {"person_id": pid, "name": data["full_name"].strip(), "login_pin": "1234 (default, change it in the profile)",
            "skills": [s.get("code") for s in a.get("skills") or []]}


_w("create_person", domains=("people",), risk="medium", on_behalf=True,
   description="PROPOSE onboarding a new person (volunteer or supervisor) the supervisor describes: name, team, "
               "languages, driving licence, skills they have, contact details. Never health data (blood type, "
               "allergies): those go in the person's form.",
   params={"full_name": {"type": "string"}, "role": {"type": "string", "enum": ["volunteer", "supervisor"]},
           "team": {"type": "string", "description": "team name from catalog, or omit"},
           "languages": {"type": "string", "description": "codes, e.g. 'pl,uk'"},
           "driving_license": {"type": "string", "description": "categories, e.g. 'B,C'"},
           "phone": {"type": "string"}, "email": {"type": "string"}, "address": {"type": "string"},
           "emergency_name": {"type": "string"}, "emergency_phone": {"type": "string"},
           "skills": {"type": "array", "items": {"type": "object", "properties": {
               "code": {"type": "string"}, "level": {"type": "integer", "description": "1-3"}}}},
           "status": {"type": "string", "enum": ["available", "unavailable"]}, "reason": {"type": "string"}},
   required=("full_name", "reason"), guard=_g_create_person,
   describe=lambda ctx, a: t("p_create_person", ctx.lang, name=a.get("full_name", "?"),
                             role=t("role_" + (a.get("role") or "volunteer"), ctx.lang),
                             skills=", ".join(s.get("code", "?") for s in a.get("skills") or []) or "—"),
   facts=lambda ctx, a: {"request": ctx.request_text[:1200], "requested_by": ctx.actor.get("full_name"),
                         "team_found": bool(_team_id(ctx.conn, a)) if (a.get("team") or a.get("team_id")) else None,
                         "same_name_exists": bool(db.scalar(ctx.conn, "SELECT 1 FROM people WHERE lower(full_name) = "
                                                                      "lower(?)", ((a.get("full_name") or "").strip(),)))}
   )(_a_create_person)


def _g_update_person(ctx: ToolContext, a: dict) -> list[str]:
    v = _person_exists(ctx, a) + _health_keys(a)
    if a.get("role") and a["role"] not in ppl.ROLES:
        v.append("role must be supervisor or volunteer")
    if (a.get("team") or a.get("team_id")) and not _team_id(ctx.conn, a):
        v.append(f"unknown team {a.get('team') or a.get('team_id')}")
    if a.get("status") and a["status"] not in ("available", "off", "unavailable"):
        v.append("status must be available, off or unavailable")
    if not any(a.get(k) not in (None, "") for k in (*PERSON_FIELDS, "role", "team", "team_id", "status", "active")):
        v.append("nothing to change")
    if a.get("active") is False and int(a.get("person_id") or 0) == ctx.actor.get("id"):
        v.append("you cannot deactivate yourself")
    return v


def _a_update_person(ctx: ToolContext, a: dict, actor: dict) -> Any:
    pid = int(a["person_id"])
    data = {k: a[k] for k in PERSON_FIELDS if a.get(k) not in (None, "")}
    if a.get("role"):
        data["role"] = a["role"]
    if a.get("team") or a.get("team_id"):
        data["team_id"] = _team_id(ctx.conn, a)
    if a.get("active") is not None:
        data["active"] = 1 if a["active"] else 0
    if data:
        ppl.update_person(ctx.conn, pid, data, actor)
    if a.get("status"):
        ppl.set_status(ctx.conn, pid, a["status"], actor)
    return {"person_id": pid, "changed": sorted([*data, *(["status"] if a.get("status") else [])])}


_w("update_person", domains=("people",), risk="medium", on_behalf=True,
   description="PROPOSE changing a person's record as the supervisor says: contact details, languages, team, role, "
               "driving licence, availability status (available/off/unavailable) or deactivation. No health data.",
   params={"person_id": {"type": "integer"}, "full_name": {"type": "string"}, "languages": {"type": "string"},
           "driving_license": {"type": "string"}, "phone": {"type": "string"}, "email": {"type": "string"},
           "address": {"type": "string"}, "emergency_name": {"type": "string"}, "emergency_phone": {"type": "string"},
           "team": {"type": "string"}, "role": {"type": "string", "enum": ["volunteer", "supervisor"]},
           "status": {"type": "string", "enum": ["available", "off", "unavailable"]},
           "active": {"type": "boolean"}, "reason": {"type": "string"}},
   required=("person_id", "reason"), guard=_g_update_person,
   describe=lambda ctx, a: t("p_update_person", ctx.lang, name=_name(ctx.conn, a.get("person_id")),
                             fields=", ".join(k for k in (*PERSON_FIELDS, "role", "team", "status", "active")
                                              if a.get(k) not in (None, "")) or "—"),
   facts=lambda ctx, a: {"request": ctx.request_text[:1200], "person": _person_brief(ctx.conn, int(a["person_id"]))}
   )(_a_update_person)


def _g_skill(ctx: ToolContext, a: dict) -> list[str]:
    v = _person_exists(ctx, a)
    if not ppl.skill_by_code(ctx.conn, str(a.get("skill_code") or "")):
        v.append(f"unknown skill code {a.get('skill_code')}")
    if a.get("level") and not 1 <= int(a["level"]) <= 3:
        v.append("level must be 1-3")
    return v


_w("grant_skill", domains=("people",), risk="medium", on_behalf=True,
   description="PROPOSE granting a skill (level 1-3, optional expiry) that the supervisor confirms the person has.",
   params={"person_id": {"type": "integer"}, "skill_code": {"type": "string"},
           "level": {"type": "integer"}, "expires_on": {"type": "string", "description": "YYYY-MM-DD or omit"},
           "reason": {"type": "string"}},
   required=("person_id", "skill_code", "reason"), guard=_g_skill,
   describe=lambda ctx, a: t("p_grant_skill", ctx.lang, name=_name(ctx.conn, a.get("person_id")),
                             skill=a.get("skill_code", "?"), level=a.get("level") or 1),
   facts=lambda ctx, a: {"request": ctx.request_text[:1200], "person": _person_brief(ctx.conn, int(a["person_id"]))}
   )(lambda ctx, a, actor: ppl.grant_skill(ctx.conn, int(a["person_id"]),
                                           ppl.skill_by_code(ctx.conn, a["skill_code"])["id"], actor,
                                           level=int(a.get("level") or 1), source="staff",
                                           expires_at=(a["expires_on"] + " 23:59:59") if a.get("expires_on") else None))

_w("revoke_skill", domains=("people",), risk="medium", on_behalf=True,
   description="PROPOSE removing a skill from a person, as the supervisor says.",
   params={"person_id": {"type": "integer"}, "skill_code": {"type": "string"}, "reason": {"type": "string"}},
   required=("person_id", "skill_code", "reason"), guard=_g_skill,
   describe=lambda ctx, a: t("p_revoke_skill", ctx.lang, name=_name(ctx.conn, a.get("person_id")),
                             skill=a.get("skill_code", "?")),
   facts=lambda ctx, a: {"request": ctx.request_text[:1200], "person": _person_brief(ctx.conn, int(a["person_id"]))}
   )(lambda ctx, a, actor: ppl.revoke_skill(ctx.conn, int(a["person_id"]),
                                            ppl.skill_by_code(ctx.conn, a["skill_code"])["id"], actor))


def _g_cert(ctx: ToolContext, a: dict) -> list[str]:
    c = db.row(ctx.conn, "SELECT status FROM certificates WHERE id = ?", (_int(a.get("certificate_id"), "certificate_id"),))
    if not c:
        return [f"certificate {a.get('certificate_id')} does not exist"]
    return [] if c["status"] == "pending" else [f"certificate is already {c['status']}"]


_w("verify_certificate", domains=("people",), risk="medium", on_behalf=True,
   description="PROPOSE accepting or rejecting a pending certificate after the supervisor checked it "
               "(accepting grants the linked skill until the certificate expires).",
   params={"certificate_id": {"type": "integer"}, "approve": {"type": "boolean"}, "note": {"type": "string"},
           "reason": {"type": "string"}},
   required=("certificate_id", "approve", "reason"), guard=_g_cert,
   describe=lambda ctx, a: t("p_verify_cert", ctx.lang, id=a.get("certificate_id"),
                             verdict=t("btn_approve" if a.get("approve") else "btn_reject", ctx.lang)),
   facts=lambda ctx, a: {"request": ctx.request_text[:1200],
                         "certificate": db.row(ctx.conn, "SELECT id, person_id, name, issuer, status FROM certificates "
                                                         "WHERE id = ?", (int(a["certificate_id"]),))}
   )(lambda ctx, a, actor: ppl.verify_certificate(ctx.conn, int(a["certificate_id"]), bool(a["approve"]), actor,
                                                  a.get("note") or a.get("reason", "")))


def _g_attendance(ctx: ToolContext, a: dict) -> list[str]:
    v = _person_exists(ctx, a)
    if a.get("action") not in ("check_in", "check_out", "no_show"):
        v.append("action must be check_in, check_out or no_show")
    if v:
        return v
    pid = int(a["person_id"])
    open_s = db.scalar(ctx.conn, "SELECT id FROM work_sessions WHERE person_id = ? AND ends_at IS NULL", (pid,))
    if a["action"] == "check_in" and open_s:
        v.append("already checked in")
    if a["action"] == "no_show":
        sid = a.get("shift_id") or fat.current_shift(ctx.conn, pid)
        if not sid or not db.scalar(ctx.conn, "SELECT 1 FROM shift_assignments WHERE shift_id = ? AND person_id = ? "
                                              "AND status = 'assigned'", (int(sid), pid)):
            v.append("the person is not assigned to that shift")
    return v


def _a_attendance(ctx: ToolContext, a: dict, actor: dict) -> Any:
    pid, action = int(a["person_id"]), a["action"]
    if action == "check_in":
        return {"session_id": fat.check_in(ctx.conn, pid, actor, shift_id=a.get("shift_id") or fat.current_shift(ctx.conn, pid))}
    if action == "check_out":
        if db.scalar(ctx.conn, "SELECT id FROM work_sessions WHERE person_id = ? AND ends_at IS NULL", (pid,)):
            fat.check_out(ctx.conn, pid, actor, reason=a.get("reason", ""))
            return {"checked_out": True}
        return fat.relieve(ctx.conn, pid, actor, reason=a.get("reason", ""))   # left a scheduled shift
    sid = int(a.get("shift_id") or fat.current_shift(ctx.conn, pid))
    fat.unassign(ctx.conn, sid, pid, actor, reason=t("no_show", "pl") + ": " + (a.get("reason") or "-"))
    return {"unassigned_from_shift": sid}


_w("record_attendance", domains=("people",), risk="medium", on_behalf=True,
   description="PROPOSE recording, for a volunteer without a phone, what the supervisor reports: check_in (started), "
               "check_out (went home / off duty) or no_show (did not come: removed from the shift so it can be "
               "refilled).",
   params={"person_id": {"type": "integer"}, "action": {"type": "string", "enum": ["check_in", "check_out", "no_show"]},
           "shift_id": {"type": "integer", "description": "omit = the shift they are on now"},
           "reason": {"type": "string"}},
   required=("person_id", "action", "reason"), guard=_g_attendance,
   describe=lambda ctx, a: t("p_attendance", ctx.lang, name=_name(ctx.conn, a.get("person_id")),
                             action=t("att_" + str(a.get("action")), ctx.lang)),
   facts=lambda ctx, a: {"request": ctx.request_text[:1200], "person": _person_brief(ctx.conn, int(a["person_id"])),
                         "fatigue": fat.fatigue(ctx.conn, int(a["person_id"]))}
   )(_a_attendance)


# ================================================================ skill catalog
def _skill_code(name: str) -> str:
    from .resolve import fold
    return "_".join(fold(name).split())[:40]


def _g_create_skill(ctx: ToolContext, a: dict) -> list[str]:
    from .resolve import fold
    name = (a.get("name") or "").strip()
    if not name:
        return [t("err_name_required", ctx.lang)]
    code = (a.get("code") or _skill_code(name)).strip()
    for r in db.rows(ctx.conn, "SELECT code, name FROM skills"):
        if r["code"] == code or fold(r["name"]) == fold(name):
            return [f"the skill already exists: {r['code']} ({r['name']})"]
    return []


def _a_create_skill(ctx: ToolContext, a: dict, actor: dict) -> Any:
    ppl.require_supervisor(actor, ppl.actor_lang(actor))
    code = (a.get("code") or _skill_code(a["name"])).strip()
    with db.tx(ctx.conn):
        sid = db.insert(ctx.conn, "skills", {"code": code, "name": a["name"].strip(),
                                             "category": a.get("category") or "general",
                                             "description": a.get("description") or None})
        logbook.add(ctx.conn, "people", f"Nowa umiejętność w katalogu: {a['name'].strip()} ({code})",
                    actor_id=actor.get("id"), actor_label=actor.get("full_name"))
    return {"code": code, "skill_id": sid}


_w("create_skill", domains=("people",), risk="medium", on_behalf=True,
   description="PROPOSE adding a skill to the catalog when the supervisor needs one that does not exist (e.g. "
               "digging, chainsaw, sign language); trainings and people can then use it.",
   params={"name": {"type": "string", "description": "e.g. 'Kopanie, prace ziemne'"},
           "category": {"type": "string", "enum": ["medical", "transport", "technical", "care", "field", "comms",
                                                   "general"]},
           "description": {"type": "string"}, "reason": {"type": "string"}},
   required=("name", "reason"), guard=_g_create_skill,
   describe=lambda ctx, a: t("p_create_skill", ctx.lang, name=a.get("name", "?")),
   facts=lambda ctx, a: {"request": ctx.request_text[:800],
                         "catalog": [f"{r['code']} ({r['name']})" for r in db.rows(ctx.conn, "SELECT code, name FROM skills")]}
   )(_a_create_skill)


# ================================================================ trainings
def _g_enroll(ctx: ToolContext, a: dict) -> list[str]:
    tr = db.row(ctx.conn, "SELECT status FROM trainings WHERE id = ?", (_int(a.get("training_id"), "training_id"),))
    if not tr:
        return [f"training {a.get('training_id')} does not exist"]
    ids = a.get("person_ids") or []
    if not ids or not isinstance(ids, list):
        return ["person_ids must be a non-empty list"]
    missing = [i for i in ids if not db.scalar(ctx.conn, "SELECT id FROM people WHERE id = ?", (int(i),))]
    return [f"unknown people {missing}"] if missing else ([] if tr["status"] != "closed" else ["training is closed"])


def _a_enroll(ctx: ToolContext, a: dict, actor: dict) -> Any:
    done = []
    for i in a["person_ids"]:
        try:
            ppl.enroll(ctx.conn, int(a["training_id"]), int(i), actor)
            done.append(int(i))
        except Exception as e:  # one already enrolled must not stop the others
            done.append(f"{i}: {e}")
    return {"enrolled": done}


_w("enroll_training", domains=("people",), risk="low",
   description="PROPOSE enrolling people in a training (ids from list_trainings / list_people).",
   params={"training_id": {"type": "integer"}, "person_ids": {"type": "array", "items": {"type": "integer"}},
           "reason": {"type": "string"}},
   required=("training_id", "person_ids", "reason"), guard=_g_enroll,
   describe=lambda ctx, a: t("p_enroll", ctx.lang, n=len(a.get("person_ids") or []), id=a.get("training_id")),
   facts=lambda ctx, a: {"training": db.row(ctx.conn, "SELECT id, title, starts_at, capacity FROM trainings WHERE id = ?",
                                            (int(a["training_id"]),)),
                         "people": [_person_brief(ctx.conn, int(i)) for i in (a.get("person_ids") or [])[:20]]}
   )(_a_enroll)


def _g_result(ctx: ToolContext, a: dict) -> list[str]:
    v = _person_exists(ctx, a)
    if a.get("result") not in ("passed", "failed", "absent"):
        v.append("result must be passed, failed or absent")
    if not db.scalar(ctx.conn, "SELECT 1 FROM trainings WHERE id = ?", (_int(a.get("training_id"), "training_id"),)):
        v.append(f"training {a.get('training_id')} does not exist")
    return v      # not enrolled yet is fine: marking a result enrols the person (people.mark_result)


_w("record_training_result", domains=("people",), risk="medium", on_behalf=True,
   description="PROPOSE recording a training result the supervisor reports (passed grants the training's skill).",
   params={"training_id": {"type": "integer"}, "person_id": {"type": "integer"},
           "result": {"type": "string", "enum": ["passed", "failed", "absent"]}, "reason": {"type": "string"}},
   required=("training_id", "person_id", "result", "reason"), guard=_g_result,
   describe=lambda ctx, a: t("p_training_result", ctx.lang, name=_name(ctx.conn, a.get("person_id")),
                             result=t("es_" + str(a.get("result")), ctx.lang), id=a.get("training_id")),
   facts=lambda ctx, a: {"request": ctx.request_text[:1200]}
   )(lambda ctx, a, actor: ppl.mark_result(ctx.conn, int(a["training_id"]), int(a["person_id"]), a["result"], actor))


# ================================================================ operations
def _g_task_status(ctx: ToolContext, a: dict) -> list[str]:
    x = prj.task(ctx.conn, _int(a.get("task_id"), "task_id"))
    if not x:
        return [f"task {a.get('task_id')} does not exist"]
    if a.get("status") not in ("open", "in_progress", "done", "cancelled"):
        return ["status must be open, in_progress, done or cancelled"]
    return [] if x["status"] != a["status"] else [f"task is already {a['status']}"]


_w("update_task_status", domains=("operations", "logistics"), risk="medium", on_behalf=True,
   description="PROPOSE changing a task's status as the supervisor reports: in_progress, done, cancelled or open.",
   params={"task_id": {"type": "integer"}, "status": {"type": "string", "enum": ["open", "in_progress", "done", "cancelled"]},
           "note": {"type": "string"}, "reason": {"type": "string"}},
   required=("task_id", "status", "reason"), guard=_g_task_status,
   describe=lambda ctx, a: t("p_task_status", ctx.lang, id=a.get("task_id"),
                             title=(prj.task(ctx.conn, int(a["task_id"])) or {}).get("title", "?"),
                             status=t("st_" + str(a.get("status")), ctx.lang)),
   facts=lambda ctx, a: {"request": ctx.request_text[:1200], "task": prj.task(ctx.conn, int(a["task_id"]))}
   )(lambda ctx, a, actor: prj.set_task_status(ctx.conn, int(a["task_id"]), a["status"], actor,
                                               note=a.get("note") or a.get("reason", "")))


def _shift_window(a: dict) -> tuple[str, str]:
    start = db.utcnow() + timedelta(hours=float(a.get("starts_in_hours") or 0))
    return db.ts(start), db.ts(start + timedelta(hours=float(a.get("duration_h") or 8)))


def _g_create_shift(ctx: ToolContext, a: dict) -> list[str]:
    v = []
    if not (a.get("title") or "").strip():
        v.append(t("err_name_required", ctx.lang))
    if not 0 <= float(a.get("starts_in_hours") or 0) <= 168:
        v.append("start must be within 7 days")
    if not 1 <= float(a.get("duration_h") or 8) <= 12:
        v.append("duration must be 1-12 hours")
    if not 1 <= int(a.get("headcount") or 1) <= 50:
        v.append("headcount must be 1-50")
    if a.get("skill_code") and not ppl.skill_by_code(ctx.conn, a["skill_code"]):
        v.append(f"unknown skill code {a['skill_code']}")
    if a.get("site_id") and not db.scalar(ctx.conn, "SELECT id FROM sites WHERE id = ?", (int(a["site_id"]),)):
        v.append(f"site {a['site_id']} does not exist")
    pid = int(a.get("project_id") or ctx.project_id or 0)
    if not db.scalar(ctx.conn, "SELECT id FROM projects WHERE id = ? AND status = 'active'", (pid,)):
        v.append("no active project for this shift")
    return v


def _a_create_shift(ctx: ToolContext, a: dict, actor: dict) -> Any:
    start, end = _shift_window(a)
    skill = ppl.skill_by_code(ctx.conn, a["skill_code"]) if a.get("skill_code") else None
    return {"shift_id": fat.create_shift(ctx.conn, {
        "project_id": int(a.get("project_id") or ctx.project_id), "title": a["title"], "starts_at": start,
        "ends_at": end, "headcount": int(a.get("headcount") or 1), "site_id": a.get("site_id"),
        "required_skill_id": skill["id"] if skill else None, "language": a.get("language")}, actor)}


_w("create_shift", domains=("people", "operations"), risk="medium",
   description="PROPOSE creating a shift (the autopilot then fills it with eligible volunteers).",
   params={"title": {"type": "string"}, "starts_in_hours": {"type": "number"}, "duration_h": {"type": "number"},
           "headcount": {"type": "integer"}, "skill_code": {"type": "string"}, "site_id": {"type": "integer"},
           "language": {"type": "string"}, "project_id": {"type": "integer"}, "reason": {"type": "string"}},
   required=("title", "reason"), guard=_g_create_shift,
   describe=lambda ctx, a: t("p_create_shift", ctx.lang, title=a.get("title", "?"), n=a.get("headcount") or 1,
                             start=local(_shift_window(a)[0], "%d.%m %H:%M")),
   facts=lambda ctx, a: {"request": ctx.request_text[:1000], "window_utc": list(_shift_window(a))}
   )(_a_create_shift)


def _g_unassign(ctx: ToolContext, a: dict) -> list[str]:
    sh = fat.shift(ctx.conn, _int(a.get("shift_id"), "shift_id"))
    if not sh:
        return [f"shift {a.get('shift_id')} does not exist"]
    return [] if any(x["person_id"] == int(a.get("person_id") or 0) for x in sh["assigned"]) else \
        [t("err_not_assigned", ctx.lang)]


_w("unassign_shift", domains=("people",), risk="medium",
   description="PROPOSE removing a person from a shift (the decision tree refills the place).",
   params={"shift_id": {"type": "integer"}, "person_id": {"type": "integer"}, "reason": {"type": "string"}},
   required=("shift_id", "person_id", "reason"), guard=_g_unassign,
   describe=lambda ctx, a: t("p_unassign", ctx.lang, name=_name(ctx.conn, a.get("person_id")),
                             shift=(fat.shift(ctx.conn, int(a["shift_id"])) or {}).get("title", "?")),
   facts=lambda ctx, a: {"request": ctx.request_text[:1000], "person": _person_brief(ctx.conn, int(a["person_id"]))}
   )(lambda ctx, a, actor: fat.unassign(ctx.conn, int(a["shift_id"]), int(a["person_id"]), actor, a.get("reason", "")))


def _g_site(ctx: ToolContext, a: dict) -> list[str]:
    if not db.scalar(ctx.conn, "SELECT id FROM sites WHERE id = ?", (_int(a.get("site_id"), "site_id"),)):
        return [f"site {a.get('site_id')} does not exist"]
    v = []
    if a.get("capacity") is not None and int(a["capacity"]) <= 0:
        v.append(t("err_capacity", ctx.lang))
    if a.get("status") and a["status"] not in ("open", "full", "closed"):
        v.append("status must be open, full or closed")
    if a.get("manager_id") and db.scalar(ctx.conn, "SELECT role FROM people WHERE id = ?", (int(a["manager_id"]),)) is None:
        v.append(f"person {a['manager_id']} does not exist")
    if not any(a.get(k) is not None for k in ("capacity", "status", "manager_id", "power", "heating", "name")):
        v.append("nothing to change")
    return v


_w("update_site", domains=("operations",), risk="medium", on_behalf=True,
   description="PROPOSE updating a shelter site as the supervisor reports: capacity, status (open/full/closed), "
               "manager, power or heating state, name.",
   params={"site_id": {"type": "integer"}, "capacity": {"type": "integer"},
           "status": {"type": "string", "enum": ["open", "full", "closed"]}, "manager_id": {"type": "integer"},
           "power": {"type": "string"}, "heating": {"type": "string"}, "name": {"type": "string"},
           "reason": {"type": "string"}},
   required=("site_id", "reason"), guard=_g_site,
   describe=lambda ctx, a: t("p_update_site", ctx.lang, name=(prj.site(ctx.conn, int(a["site_id"])) or {}).get("name", "?"),
                             fields=", ".join(f"{k}={a[k]}" for k in ("capacity", "status", "manager_id", "power",
                                                                       "heating", "name") if a.get(k) is not None)),
   facts=lambda ctx, a: {"request": ctx.request_text[:1000], "site": prj.site(ctx.conn, int(a["site_id"]))}
   )(lambda ctx, a, actor: prj.update_site(ctx.conn, int(a["site_id"]),
                                           {k: a[k] for k in ("capacity", "status", "manager_id", "power", "heating",
                                                              "name") if a.get(k) is not None}, actor))


def _g_sup(ctx: ToolContext, a: dict) -> list[str]:
    v = _person_exists(ctx, a)
    pid = int(a.get("project_id") or ctx.project_id or 0)
    if not db.scalar(ctx.conn, "SELECT id FROM projects WHERE id = ?", (pid,)):
        v.append("project does not exist")
    if a.get("action") not in ("add", "remove"):
        v.append("action must be add or remove")
    elif a["action"] == "add" and db.scalar(ctx.conn, "SELECT role FROM people WHERE id = ?",
                                           (int(a.get("person_id") or 0),)) != "supervisor":
        v.append(t("err_not_supervisor", ctx.lang))
    elif a["action"] == "remove" and len(prj.supervisors(ctx.conn, pid)) <= 1:
        v.append(t("err_last_supervisor", ctx.lang))
    return v


_w("manage_supervisors", domains=("operations",), risk="medium", on_behalf=True,
   description="PROPOSE adding or removing a supervisor of an incident/project.",
   params={"person_id": {"type": "integer"}, "action": {"type": "string", "enum": ["add", "remove"]},
           "project_id": {"type": "integer", "description": "omit = current incident"}, "reason": {"type": "string"}},
   required=("person_id", "action", "reason"), guard=_g_sup,
   describe=lambda ctx, a: t("p_supervisor_" + ("add" if a.get("action") == "add" else "remove"), ctx.lang,
                             name=_name(ctx.conn, a.get("person_id")), project=int(a.get("project_id") or ctx.project_id or 0)),
   facts=lambda ctx, a: {"request": ctx.request_text[:1000],
                         "supervisors_now": [s["full_name"] for s in prj.supervisors(ctx.conn, int(a.get("project_id")
                                                                                                   or ctx.project_id or 0))]}
   )(lambda ctx, a, actor: (prj.add_supervisor if a["action"] == "add" else prj.remove_supervisor)(
       ctx.conn, int(a.get("project_id") or ctx.project_id), int(a["person_id"]), actor))


def _g_close(ctx: ToolContext, a: dict) -> list[str]:
    p = db.row(ctx.conn, "SELECT status FROM projects WHERE id = ?", (_int(a.get("project_id"), "project_id"),))
    if not p:
        return [f"project {a.get('project_id')} does not exist"]
    return [] if p["status"] == "active" else [f"project is already {p['status']}"]


_w("close_incident", domains=("operations",), risk="medium", on_behalf=True,
   description="PROPOSE closing an incident (project) the supervisor says is over; it leaves the autopilot.",
   params={"project_id": {"type": "integer"}, "reason": {"type": "string"}},
   required=("project_id", "reason"), guard=_g_close,
   describe=lambda ctx, a: t("p_close_incident", ctx.lang,
                             name=(prj.project(ctx.conn, int(a["project_id"])) or {}).get("name", "?")),
   facts=lambda ctx, a: {"request": ctx.request_text[:1000],
                         "open_tasks": len(prj.tasks(ctx.conn, int(a["project_id"]), open_only=True))}
   )(lambda ctx, a, actor: prj.set_project_status(ctx.conn, int(a["project_id"]), "closed", actor))


def _g_note(ctx: ToolContext, a: dict) -> list[str]:
    if not (a.get("text") or "").strip():
        return ["text is empty"]
    if a.get("channel") and a["channel"] not in ("radio", "phone", "in_person", "message", "note"):
        return ["channel must be radio, phone, in_person, message or note"]
    return [] if ctx.project_id else ["no active project"]


_w("add_log_note", domains=("operations", "reports"), risk="low", on_behalf=True,
   description="PROPOSE writing a communication-log entry the supervisor dictates (e.g. a radio message received).",
   params={"text": {"type": "string"}, "channel": {"type": "string", "enum": ["radio", "phone", "in_person", "message", "note"]},
           "reason": {"type": "string"}},
   required=("text", "reason"), guard=_g_note,
   describe=lambda ctx, a: t("p_note", ctx.lang, text=str(a.get("text", ""))[:80]),
   facts=lambda ctx, a: {"request": ctx.request_text[:1000]}
   )(lambda ctx, a, actor: prj.add_note(ctx.conn, ctx.project_id, a["text"], actor, channel=a.get("channel") or "note"))


def _a_autopilot(ctx: ToolContext, a: dict, actor: dict) -> Any:
    mode = "auto" if a.get("on") else "manual"
    with db.tx(ctx.conn):
        db.set_setting(ctx.conn, "autonomy", mode)
    return {"autonomy": mode}


_w("set_autopilot", domains=("operations",), risk="medium", on_behalf=True,
   description="PROPOSE switching the autopilot on (AI acts by itself within the rules) or off (manual: every AI "
               "action waits for a supervisor), as the supervisor asks.",
   params={"on": {"type": "boolean"}, "reason": {"type": "string"}},
   required=("on", "reason"),
   describe=lambda ctx, a: t("p_autopilot", ctx.lang, mode=t("aut_auto" if a.get("on") else "aut_manual", ctx.lang)),
   facts=lambda ctx, a: {"request": ctx.request_text[:600]}
   )(_a_autopilot)


# ================================================================ logistics (physical facts the supervisor reports)
def _g_receive(ctx: ToolContext, a: dict) -> list[str]:
    v = []
    if not inv.item(ctx.conn, _int(a.get("item_id"), "item_id")):
        v.append(f"item {a.get('item_id')} does not exist")
    try:
        _loc(ctx.conn, a.get("location"))
    except ValueError as e:
        v.append(str(e))
    if not 0 < float(a.get("qty") or 0) <= 1_000_000:
        v.append("qty must be positive")
    return v


_w("receive_stock", domains=("logistics",), risk="medium", on_behalf=True,
   description="PROPOSE recording a delivery or donation that arrived (item, quantity, where, optional expiry/lot).",
   params={"item_id": {"type": "integer"}, "qty": {"type": "number"},
           "location": {"type": "string", "description": "'warehouse:1' or 'site:2'"},
           "expires_on": {"type": "string", "description": "YYYY-MM-DD or omit"}, "lot_code": {"type": "string"},
           "reason": {"type": "string"}},
   required=("item_id", "qty", "location", "reason"), guard=_g_receive,
   describe=lambda ctx, a: t("p_receive", ctx.lang, qty=a.get("qty"), item=(inv.item(ctx.conn, int(a["item_id"])) or {}).get("name", "?"),
                             loc=a.get("location")),
   facts=lambda ctx, a: {"request": ctx.request_text[:1000]}
   )(lambda ctx, a, actor: inv.receive(ctx.conn, int(a["item_id"]), *_loc(ctx.conn, a["location"]), float(a["qty"]), actor,
                                       expires_on=a.get("expires_on"), lot_code=a.get("lot_code"),
                                       project_id=ctx.project_id))


def _g_transfer(ctx: ToolContext, a: dict) -> list[str]:
    v = []
    if not inv.item(ctx.conn, _int(a.get("item_id"), "item_id")):
        return [f"item {a.get('item_id')} does not exist"]
    try:
        fk, fid = _loc(ctx.conn, a.get("from_location"))
        _loc(ctx.conn, a.get("to_location"))
    except ValueError as e:
        return [str(e)]
    qty = float(a.get("qty") or 0)
    if qty <= 0:
        v.append("qty must be positive")
    elif qty > inv.available(ctx.conn, int(a["item_id"]), fk, fid) + 1e-9:
        v.append(f"only {inv.available(ctx.conn, int(a['item_id']), fk, fid)} available at {a['from_location']}")
    return v


_w("transfer_stock", domains=("logistics",), risk="medium", on_behalf=True,
   description="PROPOSE recording stock that was physically moved between locations.",
   params={"item_id": {"type": "integer"}, "qty": {"type": "number"}, "from_location": {"type": "string"},
           "to_location": {"type": "string"}, "reason": {"type": "string"}},
   required=("item_id", "qty", "from_location", "to_location", "reason"), guard=_g_transfer,
   describe=lambda ctx, a: t("p_transfer", ctx.lang, qty=a.get("qty"),
                             item=(inv.item(ctx.conn, int(a["item_id"])) or {}).get("name", "?"),
                             src=a.get("from_location"), dst=a.get("to_location")),
   facts=lambda ctx, a: {"request": ctx.request_text[:1000]}
   )(lambda ctx, a, actor: inv.transfer(ctx.conn, int(a["item_id"]), float(a["qty"]), *_loc(ctx.conn, a["from_location"]),
                                        *_loc(ctx.conn, a["to_location"]), actor, project_id=ctx.project_id))


def _g_consume(ctx: ToolContext, a: dict) -> list[str]:
    if not inv.item(ctx.conn, _int(a.get("item_id"), "item_id")):
        return [f"item {a.get('item_id')} does not exist"]
    sid = _int(a.get("site_id"), "site_id")
    if not db.scalar(ctx.conn, "SELECT id FROM sites WHERE id = ?", (sid,)):
        return [f"site {sid} does not exist"]
    qty = float(a.get("qty") or 0)
    if qty <= 0:
        return ["qty must be positive"]
    have = inv.on_hand(ctx.conn, int(a["item_id"]), "site", sid)
    return [] if qty <= have + 1e-9 else [f"only {have} on hand at site {sid}"]


_w("consume_stock", domains=("logistics",), risk="medium", on_behalf=True,
   description="PROPOSE recording supplies used or handed out at a site.",
   params={"item_id": {"type": "integer"}, "site_id": {"type": "integer"}, "qty": {"type": "number"},
           "reason": {"type": "string"}},
   required=("item_id", "site_id", "qty", "reason"), guard=_g_consume,
   describe=lambda ctx, a: t("p_consume", ctx.lang, qty=a.get("qty"),
                             item=(inv.item(ctx.conn, int(a["item_id"])) or {}).get("name", "?"),
                             site=(prj.site(ctx.conn, int(a["site_id"])) or {}).get("name", "?")),
   facts=lambda ctx, a: {"request": ctx.request_text[:1000]}
   )(lambda ctx, a, actor: inv.consume(ctx.conn, int(a["item_id"]), int(a["site_id"]), float(a["qty"]), actor,
                                       note=a.get("reason", "")))


def _g_res(ctx: ToolContext, a: dict) -> list[str]:
    r = db.row(ctx.conn, "SELECT status FROM reservations WHERE id = ?", (_int(a.get("reservation_id"), "reservation_id"),))
    if not r:
        return [f"reservation {a.get('reservation_id')} does not exist"]
    if a.get("action") not in ("fulfill", "cancel"):
        return ["action must be fulfill or cancel"]
    return [] if r["status"] == "active" else [f"reservation is already {r['status']}"]


_w("settle_reservation", domains=("logistics",), risk="medium", on_behalf=True,
   description="PROPOSE marking a reservation as delivered (fulfill: stock moves to the site) or cancelling it.",
   params={"reservation_id": {"type": "integer"}, "action": {"type": "string", "enum": ["fulfill", "cancel"]},
           "reason": {"type": "string"}},
   required=("reservation_id", "action", "reason"), guard=_g_res,
   describe=lambda ctx, a: t("p_reservation_" + ("fulfill" if a.get("action") == "fulfill" else "cancel"), ctx.lang,
                             id=a.get("reservation_id")),
   facts=lambda ctx, a: {"request": ctx.request_text[:1000]}
   )(lambda ctx, a, actor: (inv.fulfill_reservation if a["action"] == "fulfill" else inv.cancel_reservation)(
       ctx.conn, int(a["reservation_id"]), actor))


def _g_dispose(ctx: ToolContext, a: dict) -> list[str]:
    q = db.scalar(ctx.conn, "SELECT qty FROM stock_lots WHERE id = ?", (_int(a.get("lot_id"), "lot_id"),))
    if q is None:
        return [f"lot {a.get('lot_id')} does not exist"]
    return [] if q > 0 else ["lot is already empty"]


_w("dispose_lot", domains=("logistics",), risk="medium", on_behalf=True,
   description="PROPOSE disposing of a stock lot (expired or damaged), as the supervisor reports.",
   params={"lot_id": {"type": "integer"}, "reason": {"type": "string"}},
   required=("lot_id", "reason"), guard=_g_dispose,
   describe=lambda ctx, a: t("p_dispose", ctx.lang, id=a.get("lot_id")),
   facts=lambda ctx, a: {"request": ctx.request_text[:1000],
                         "lot": db.row(ctx.conn, "SELECT id, item_id, qty, expires_on FROM stock_lots WHERE id = ?",
                                       (int(a["lot_id"]),))}
   )(lambda ctx, a, actor: inv.dispose_lot(ctx.conn, int(a["lot_id"]), actor, reason=a.get("reason") or "expired"))


def _g_asset(ctx: ToolContext, a: dict) -> list[str]:
    if not db.scalar(ctx.conn, "SELECT id FROM assets WHERE id = ?", (_int(a.get("asset_id"), "asset_id"),)):
        return [f"asset {a.get('asset_id')} does not exist"]
    if a.get("action") not in ("refuel", "move"):
        return ["action must be refuel or move"]
    try:
        _loc(ctx.conn, a.get("location"))
    except ValueError as e:
        return [str(e)]
    if a["action"] == "refuel" and not 0 < float(a.get("liters") or 0) <= 1000:
        return ["liters must be 1-1000"]
    if a.get("status") and a["status"] not in ("available", "in_use", "maintenance", "lost"):
        return ["status must be available, in_use, maintenance or lost"]
    return []


_w("update_asset", domains=("logistics",), risk="medium", on_behalf=True,
   description="PROPOSE recording, as the supervisor reports, that an asset was refuelled (liters taken from "
               "'location') or moved to 'location' (optionally with a new status).",
   params={"asset_id": {"type": "integer"}, "action": {"type": "string", "enum": ["refuel", "move"]},
           "location": {"type": "string", "description": "fuel source for refuel, destination for move"},
           "liters": {"type": "number"}, "status": {"type": "string"}, "reason": {"type": "string"}},
   required=("asset_id", "action", "location", "reason"), guard=_g_asset,
   describe=lambda ctx, a: t("p_asset_" + ("refuel" if a.get("action") == "refuel" else "move"), ctx.lang,
                             name=db.scalar(ctx.conn, "SELECT name FROM assets WHERE id = ?", (int(a["asset_id"]),)) or "?",
                             liters=a.get("liters"), loc=a.get("location")),
   facts=lambda ctx, a: {"request": ctx.request_text[:1000]}
   )(lambda ctx, a, actor: inv.refuel(ctx.conn, int(a["asset_id"]), float(a["liters"]), *_loc(ctx.conn, a["location"]), actor)
     if a["action"] == "refuel" else
     inv.move_asset(ctx.conn, int(a["asset_id"]), *_loc(ctx.conn, a["location"]), actor, status=a.get("status"),
                    project_id=ctx.project_id))
