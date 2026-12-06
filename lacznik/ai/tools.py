"""Tools the agents can call.

Read tools run immediately and return facts computed from the database.
Write tools never run immediately: a call becomes a *proposal* which goes through
  1. the deterministic guard (same rules as the services, cannot be talked around),
  2. an independent verifier model (another model family),
  3. the autonomy policy (auto-execute or wait for a human).

Design rule: agents plan, assign and notify. Physical facts (stock moved, fuel added,
someone checked in or out) are never decided by the AI: the tools that record them
(tools_admin.py, `on_behalf=True`) run only when a human supervisor states the fact in the
chat, the IDE or MCP, and never from the autopilot.
Person data given to models is redacted: no phone, address, blood type or allergies.
"""
from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Callable

from .. import db, logbook
from ..i18n import local, t
from ..services import ServiceError
from ..services import fatigue as fat
from ..services import inventory as inv
from ..services import notify
from ..services import people as ppl
from ..services import projects as prj
from ..services import shelters as shl
from ..services import situation

MAX_TOOL_OUTPUT = 7000


@dataclass
class ToolContext:
    conn: sqlite3.Connection
    actor: dict
    lang: str = "pl"
    project_id: int | None = None
    run_id: str = ""
    source: str = "chat"          # chat | acp | autopilot | rules
    request_text: str = ""
    evidence: list[dict] = field(default_factory=list)
    trace: Any = None             # trace.Trace recording why each proposal was made


@dataclass
class Tool:
    name: str
    domains: tuple[str, ...]
    kind: str                      # read | write
    description: str
    params: dict
    required: tuple[str, ...]
    fn: Callable[[ToolContext, dict], Any]
    risk: str = "low"              # low | medium | high (write tools)
    min_role: str = "supervisor"   # supervisor | volunteer
    guard: Callable[[ToolContext, dict], list[str]] | None = None
    describe: Callable[[ToolContext, dict], str] | None = None
    facts: Callable[[ToolContext, dict], dict] | None = None
    on_behalf: bool = False        # records a fact/decision for the supervisor who asked (see tools_admin.py)

    def schema(self) -> dict:
        return {"type": "function", "function": {
            "name": self.name, "description": self.description,
            "parameters": {"type": "object", "properties": self.params, "required": list(self.required)}}}


REGISTRY: dict[str, Tool] = {}


def tool(**kw) -> Callable:
    def deco(fn: Callable) -> Callable:
        REGISTRY[kw["name"]] = Tool(fn=fn, **kw)
        return fn
    return deco


def compact(obj: Any) -> str:
    text = json.dumps(obj, ensure_ascii=False, default=str, separators=(",", ":"))
    if len(text) > MAX_TOOL_OUTPUT:
        text = text[:MAX_TOOL_OUTPUT] + '…"(truncated)"'
    return text


def schemas(domains: list[str], actor: dict, include_write: bool = True) -> list[dict]:
    out = []
    for tl in REGISTRY.values():
        if not set(tl.domains) & set(domains) and "all" not in tl.domains:
            continue
        if tl.kind == "write":
            if not include_write:
                continue
            if tl.min_role == "supervisor" and not ppl.is_supervisor(actor):
                continue
        out.append(tl.schema())
    return out


def _int(v: Any, name: str) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ServiceError(f"{name} must be an integer") from None


def _person_brief(conn: sqlite3.Connection, pid: int) -> dict | None:
    p = ppl.get_person(conn, pid)
    if not p:
        return None
    out = ppl.redact(p, ppl.person_skills(conn, pid, include_expired=False))
    out["fatigue_now"] = fat.fatigue(conn, pid)["score"]
    return out


def _name(conn: sqlite3.Connection, pid: Any) -> str:
    if isinstance(pid, dict) and "$ref" in pid:   # a person created by an earlier step of the plan
        return str(pid.get("label") or f"(#{pid['$ref']})")
    if isinstance(pid, str) and not pid.strip().isdigit():
        return pid                                  # already a name (summary of a step that is not run yet)
    try:
        return db.scalar(conn, "SELECT full_name FROM people WHERE id = ?", (int(pid),)) or f"#{pid}"
    except (TypeError, ValueError):
        return f"#{pid}"


# ======================================================================== read tools
@tool(name="situation", domains=("all",), kind="read",
      description="Current situation computed by the system: counts, alerts (fatigue, stock, expiry, generators, "
                  "urgent tasks, shelter occupancy), limits. Call this first.", params={}, required=())
def _situation(ctx: ToolContext, a: dict) -> Any:
    return situation.for_ai(ctx.conn, ctx.project_id, "en")


@tool(name="list_people", domains=("people",), kind="read",
      description="List staff and volunteers (redacted: no contact or health data) with skills, languages, status "
                  "and current fatigue score 0-100.",
      params={"role": {"type": "string", "enum": ["supervisor", "volunteer"]},
              "skill": {"type": "string", "description": "skill code, e.g. first_aid"},
              "status": {"type": "string", "enum": ["available", "on_shift", "off", "unavailable"]}},
      required=())
def _list_people(ctx: ToolContext, a: dict) -> Any:
    out = []
    for p in ppl.list_people(ctx.conn, role=a.get("role"), skill_code=a.get("skill"), status=a.get("status")):
        r = ppl.redact(p)
        r["fatigue"] = fat.fatigue(ctx.conn, p["id"])["score"]
        out.append(r)
    return out


@tool(name="person_profile", domains=("people",), kind="read",
      description="One person's redacted profile: skills with expiry, certificates status, fatigue details, "
                  "upcoming shifts and open tasks.",
      params={"person_id": {"type": "integer"}}, required=("person_id",))
def _person_profile(ctx: ToolContext, a: dict) -> Any:
    pid = _int(a.get("person_id"), "person_id")
    p = ppl.get_person(ctx.conn, pid)
    if not p:
        raise ServiceError(f"no person {pid}")
    out = ppl.redact(p, [])
    out["skills"] = [{"code": s["code"], "level": s["level"], "valid": s["valid"], "expires": s["expires_at"]}
                     for s in ppl.person_skills(ctx.conn, pid)]
    out["certificates"] = [{"name": c["name"], "status": c["status"], "expires_on": c["expires_on"]}
                           for c in ppl.certificates(ctx.conn, pid)]
    out["fatigue"] = fat.fatigue(ctx.conn, pid)
    out["upcoming_shifts"] = db.rows(ctx.conn, """SELECT s.id, s.title, s.starts_at, s.ends_at FROM shift_assignments a
                                                  JOIN shifts s ON s.id = a.shift_id WHERE a.person_id = ? AND
                                                  a.status = 'assigned' AND s.ends_at > ? ORDER BY s.starts_at""",
                                     (pid, db.ts()))
    out["open_tasks"] = [{"id": x["id"], "title": x["title"], "status": x["status"]}
                         for x in prj.tasks(ctx.conn, assignee_id=pid, open_only=True)]
    return out


@tool(name="fatigue_board", domains=("people",), kind="read",
      description="Everyone who works shifts, most tired first: fatigue score now, hours in 24 h, continuous hours, "
                  "and projected fatigue at the end of their next shift.", params={}, required=())
def _fatigue_board(ctx: ToolContext, a: dict) -> Any:
    out = []
    for r in fat.board(ctx.conn)[:20]:
        f, n = r["fatigue"], r["next_shift"]
        out.append({"person_id": r["person"]["id"], "name": r["person"]["full_name"], "fatigue": f["score"],
                    "level": f["level"], "hours_24h": f["hours_24h"], "continuous_h": f["continuous_h"],
                    "on_duty": f["on_duty"], "self_report": f["self"],
                    "next_shift": {"id": n["id"], "title": n["title"], "starts": n["starts_at"],
                                   "projected_end_fatigue": n["projected"]["score"]} if n else None})
    return out


@tool(name="list_shifts", domains=("people",), kind="read",
      description="Shifts in the next hours with required skill, headcount, who is assigned and how many are missing.",
      params={"hours_ahead": {"type": "number", "description": "default 24"}}, required=())
def _list_shifts(ctx: ToolContext, a: dict) -> Any:
    out = []
    for s in fat.shifts(ctx.conn, ctx.project_id, hours_ahead=float(a.get("hours_ahead") or 24)):
        out.append({"shift_id": s["id"], "title": s["title"], "site": s["site_name"], "starts_utc": s["starts_at"],
                    "ends_utc": s["ends_at"], "required_skill": s["skill_name"], "language": s["language"],
                    "headcount": s["headcount"], "missing": s["missing"],
                    "assigned": [{"person_id": x["person_id"], "name": x["full_name"],
                                  "projected_end_fatigue": x["projected"]["score"]} for x in s["assigned"]]})
    return out


@tool(name="shift_candidates", domains=("people",), kind="read",
      description="Ranked candidates for a shift with eligibility. Ineligible candidates list the violated limits "
                  "(no_skill, overlap, hours_24h, continuous, fatigue_red, unavailable).",
      params={"shift_id": {"type": "integer"}}, required=("shift_id",))
def _shift_candidates(ctx: ToolContext, a: dict) -> Any:
    return [{"person_id": c["person_id"], "name": c["name"], "eligible": c["eligible"], "violations": c["violations"],
             "score": c["score"], "skill_level": c["skill_level"], "languages": c["languages"],
             "fatigue_at_start": (c["at_start"] or {}).get("score"),
             "hours_24h_after": (c["projected"] or {}).get("hours_24h")}
            for c in fat.candidates_for_shift(ctx.conn, _int(a.get("shift_id"), "shift_id"), limit=8)]


@tool(name="task_candidates", domains=("people", "operations"), kind="read",
      description="Ranked candidates for a task (skill, fatigue, workload, language).",
      params={"task_id": {"type": "integer"}}, required=("task_id",))
def _task_candidates(ctx: ToolContext, a: dict) -> Any:
    return prj.candidates_for_task(ctx.conn, _int(a.get("task_id"), "task_id"), limit=8)


@tool(name="list_trainings", domains=("people",), kind="read",
      description="Planned and past trainings, the skill each grants and enrolment counts.", params={}, required=())
def _list_trainings(ctx: ToolContext, a: dict) -> Any:
    return [{"id": x["id"], "title": x["title"], "skill": x["skill_name"], "starts_utc": x["starts_at"],
             "status": x["status"], "enrolled": x["enrolled"], "passed": x["passed"], "capacity": x["capacity"]}
            for x in ppl.trainings(ctx.conn)]


@tool(name="list_tasks", domains=("operations", "reports"), kind="read",
      description="Tasks with computed priority (higher = more urgent), status, assignee, required skill and site.",
      params={"status": {"type": "string", "enum": ["open", "assigned", "in_progress", "done", "cancelled"]},
              "open_only": {"type": "boolean"}}, required=())
def _list_tasks(ctx: ToolContext, a: dict) -> Any:
    rows = prj.tasks(ctx.conn, ctx.project_id, status=a.get("status"), open_only=bool(a.get("open_only", True)))
    return [{"task_id": x["id"], "title": x["title"], "priority": x["priority"], "severity": x["severity"],
             "status": x["status"], "assignee": x["assignee_name"], "assignee_id": x["assignee_id"],
             "required_skill": x["skill_code"], "language": x["language"], "site_id": x["site_id"],
             "site": x["site_name"], "people_affected": x["people_affected"], "vulnerable": bool(x["vulnerable"])}
            for x in rows[:40]]


@tool(name="list_sites", domains=("operations", "logistics", "reports"), kind="read",
      description="Open shelter sites of the project: occupancy, capacity, vulnerable people, power, team, and the "
                  "most urgent supply forecast per site.", params={}, required=())
def _list_sites(ctx: ToolContext, a: dict) -> Any:
    out = []
    for s in prj.sites(ctx.conn, ctx.project_id, open_only=True):
        fc = inv.forecast_site(ctx.conn, s["id"])
        out.append({"site_id": s["id"], "name": s["name"], "psp_id": s["shelter_id"], "occupancy": s["occupancy"],
                    "capacity": s["capacity"], "vulnerable": s["vulnerable"], "power": s["power"],
                    "team": s["team_name"], "manager": s["manager_name"],
                    "supplies": [{"item_id": f["item_id"], "item": f["item"], "hours_left": f["hours_left"],
                                  "status": f["status"]} for f in fc]})
    return out


@tool(name="find_shelters", domains=("operations",), kind="read",
      description="Official PSP refuge points (gdziesieukryc.pl data) near a site or coordinates. PSP data has no "
                  "capacity; 'Na żądanie' means access is not guaranteed.",
      params={"near_site_id": {"type": "integer"}, "lat": {"type": "number"}, "lon": {"type": "number"},
              "radius_km": {"type": "number"},
              "availability": {"type": "string", "enum": ["Całodobowa", "Określone godziny", "Na żądanie"]}},
      required=())
def _find_shelters(ctx: ToolContext, a: dict) -> Any:
    lat, lon = a.get("lat"), a.get("lon")
    if a.get("near_site_id"):
        s = prj.site(ctx.conn, _int(a["near_site_id"], "near_site_id"))
        if not s or s["lat"] is None:
            raise ServiceError("site has no coordinates")
        lat, lon = s["lat"], s["lon"]
    if lat is None or lon is None:
        raise ServiceError("give near_site_id or lat and lon")
    res = shl.search(ctx.conn, near_lat=float(lat), near_lon=float(lon), radius_km=float(a.get("radius_km") or 2),
                     availability=a.get("availability"), limit=8)
    return [{"shelter_id": r["id"], "address": r["address"], "availability": r["availability"],
             "distance_km": r["distance_km"]} for r in res]


@tool(name="stock_status", domains=("logistics",), kind="read",
      description="Stock per location: usable on hand, expired, reserved, available, nearest expiry. "
                  "Location like 'warehouse:1' or 'site:2'; omit for every location.",
      params={"location": {"type": "string"}}, required=())
def _stock_status(ctx: ToolContext, a: dict) -> Any:
    locs: list[tuple[str, int]] = []
    if a.get("location"):
        kind, _, lid = str(a["location"]).partition(":")
        locs.append((kind, _int(lid, "location id")))
    else:
        locs += [("warehouse", w["id"]) for w in inv.warehouses(ctx.conn)]
        locs += [("site", s["id"]) for s in prj.sites(ctx.conn, ctx.project_id, open_only=True)]
    out = []
    for kind, lid in locs:
        out.append({"location": f"{kind}:{lid}", "name": inv.location_name(ctx.conn, kind, lid),
                    "items": [{"item_id": s["id"], "item": s["name"], "unit": s["unit"], "on_hand": s["on_hand"],
                               "reserved": s["reserved"], "available": s["available"], "expired": s["expired"],
                               "nearest_expiry": s["nearest_expiry"]} for s in inv.stock_summary(ctx.conn, kind, lid)]})
    return out


@tool(name="forecast", domains=("logistics", "reports"), kind="read",
      description="Hours of supply left per site and item: burn rate = max(modelled from occupancy, measured from "
                  "the last 24 h), incoming reservations, quantity missing for the next 24 h.",
      params={"site_id": {"type": "integer"}}, required=())
def _forecast(ctx: ToolContext, a: dict) -> Any:
    sites = [prj.site(ctx.conn, _int(a["site_id"], "site_id"))] if a.get("site_id") else \
        prj.sites(ctx.conn, ctx.project_id, open_only=True)
    return [{"site_id": s["id"], "site": s["name"], "occupancy": s["occupancy"],
             "items": inv.forecast_site(ctx.conn, s["id"])} for s in sites if s]


@tool(name="expiring_stock", domains=("logistics",), kind="read",
      description="Stock lots that are expired or expire soon (FEFO picking uses the earliest first).",
      params={"days": {"type": "integer"}}, required=())
def _expiring(ctx: ToolContext, a: dict) -> Any:
    return [{"lot_id": x["id"], "item": x["item_name"], "qty": x["qty"], "unit": x["unit"],
             "location": x["location_name"], "expires_on": x["expires_on"], "days_left": x["days_left"]}
            for x in inv.expiring(ctx.conn, int(a.get("days") or 7))]


@tool(name="assets_status", domains=("logistics",), kind="read",
      description="Assets (generators, vehicles, radios, heaters): status, location, fuel now and runtime left.",
      params={}, required=())
def _assets(ctx: ToolContext, a: dict) -> Any:
    return [{"asset_id": x["id"], "name": x["name"], "kind": x["kind"], "status": x["status"],
             "location": x["location_name"], "fuel_l": x["fuel_now"], "runtime_h": x["runtime_h"],
             "low": x["low"]} for x in inv.assets(ctx.conn, ctx.project_id)]


@tool(name="allocation_plan", domains=("logistics",), kind="read",
      description="If warehouse stock cannot cover every active reservation of an item, who gets it first "
                  "(priority, share of vulnerable people, deadline).",
      params={"item_id": {"type": "integer"}, "warehouse_id": {"type": "integer"}}, required=("item_id", "warehouse_id"))
def _allocation(ctx: ToolContext, a: dict) -> Any:
    return inv.allocation_plan(ctx.conn, _int(a.get("item_id"), "item_id"), _int(a.get("warehouse_id"), "warehouse_id"))


@tool(name="project_log", domains=("reports", "operations"), kind="read",
      description="Project log entries (id, time, kind, actor, text). Kinds: comm, status, task, people, resource, "
                  "shelter, training, ai. Cite entries as [#id].",
      params={"since_hours": {"type": "number"}, "kinds": {"type": "array", "items": {"type": "string"}},
              "limit": {"type": "integer"}}, required=())
def _project_log(ctx: ToolContext, a: dict) -> Any:
    rows = logbook.entries(ctx.conn, ctx.project_id, kinds=a.get("kinds") or None,
                           limit=min(int(a.get("limit") or 60), 150), include_global=False)
    since = db.utcnow() - timedelta(hours=float(a.get("since_hours") or 48))
    return [{"id": e["id"], "time": local(e["ts"]), "kind": e["kind"], "actor": e["actor_label"], "text": e["text"]}
            for e in rows if db.parse_ts(e["ts"]) >= since]


# ======================================================================== write tools (proposals)
def _w(name: str, **kw) -> Callable:
    return tool(name=name, kind="write", **kw)


# ---- assign_task
def _g_assign_task(ctx: ToolContext, a: dict) -> list[str]:
    x = prj.task(ctx.conn, _int(a.get("task_id"), "task_id"))
    if not x:
        return [f"task {a.get('task_id')} does not exist"]
    if x["status"] in ("done", "cancelled"):
        return [t("err_task_closed", ctx.lang)]
    pid = _int(a.get("person_id"), "person_id")
    if not ppl.get_person(ctx.conn, pid):
        return [f"person {pid} does not exist"]
    if x["assignee_id"] == pid:
        return [f"task already assigned to {_name(ctx.conn, pid)}"]
    return [t("v_" + v, ctx.lang) for v in prj.check_task_assignee(ctx.conn, x, pid)]


def _f_assign_task(ctx: ToolContext, a: dict) -> dict:
    x = prj.task(ctx.conn, int(a["task_id"]))
    cands = [c for c in prj.candidates_for_task(ctx.conn, int(a["task_id"]), limit=5) if c["eligible"]][:3]
    return {"task": {k: x[k] for k in ("id", "title", "status", "severity", "priority", "skill_code", "language",
                                       "site_name", "people_affected", "vulnerable", "assignee_name")},
            "candidate": _person_brief(ctx.conn, int(a["person_id"])),
            "candidate_check": prj.check_task_assignee(ctx.conn, x, int(a["person_id"])),
            "best_other_eligible": cands}


_w("assign_task", domains=("operations", "people"), risk="medium",
   description="PROPOSE assigning a task to a person. Verified before it happens.",
   params={"task_id": {"type": "integer"}, "person_id": {"type": "integer"},
           "reason": {"type": "string", "description": "why this person (facts from tools)"}},
   required=("task_id", "person_id", "reason"), guard=_g_assign_task,
   describe=lambda ctx, a: t("p_assign_task", ctx.lang, id=a.get("task_id"),
                             title=(prj.task(ctx.conn, int(a["task_id"])) or {}).get("title", "?"),
                             name=_name(ctx.conn, a.get("person_id"))),
   facts=_f_assign_task)(lambda ctx, a, actor: prj.assign_task(ctx.conn, int(a["task_id"]), int(a["person_id"]), actor,
                                                               note=a.get("reason", "")))


# ---- create_task
def _g_create_task(ctx: ToolContext, a: dict) -> list[str]:
    v = []
    title = (a.get("title") or "").strip()
    if not title:
        v.append(t("err_name_required", ctx.lang))
    if not 1 <= int(a.get("severity") or 3) <= 5:
        v.append("severity must be 1-5")
    if a.get("required_skill") and not ppl.skill_by_code(ctx.conn, a["required_skill"]):
        v.append(f"unknown skill code {a['required_skill']}")
    if a.get("site_id") and not db.scalar(ctx.conn, "SELECT id FROM sites WHERE id = ?", (int(a["site_id"]),)):
        v.append(f"site {a['site_id']} does not exist")
    if a.get("project_id") and not _target_project(ctx, a):
        v.append(f"project {a['project_id']} is not an active project")
    low = title.lower()
    for x in prj.tasks(ctx.conn, _target_project(ctx, a), open_only=True):
        other = x["title"].lower()
        if low and (low == other or (len(low) > 12 and (low in other or other in low))):
            v.append(f"duplicate of open task #{x['id']} “{x['title']}”")
            break
    return v


def _a_create_task(ctx: ToolContext, a: dict, actor: dict) -> Any:
    skill = ppl.skill_by_code(ctx.conn, a["required_skill"]) if a.get("required_skill") else None
    return prj.create_task(ctx.conn, {"project_id": _target_project(ctx, a), "title": a["title"],
                                      "description": a.get("description"), "severity": a.get("severity") or 3,
                                      "people_affected": a.get("people_affected") or 0,
                                      "vulnerable": bool(a.get("vulnerable")), "site_id": a.get("site_id"),
                                      "language": a.get("language"),
                                      "required_skill_id": skill["id"] if skill else None}, actor)


_w("create_task", domains=("operations", "logistics"), risk="medium", min_role="volunteer",
   description="PROPOSE a new task (need, job to do). Not for duplicates of open tasks.",
   params={"title": {"type": "string"}, "description": {"type": "string"},
           "severity": {"type": "integer", "description": "1 (low) - 5 (life-threatening)"},
           "people_affected": {"type": "integer"}, "vulnerable": {"type": "boolean"},
           "required_skill": {"type": "string", "description": "skill code or omit"},
           "site_id": {"type": "integer"}, "language": {"type": "string", "description": "e.g. uk"},
           "project_id": {"type": "integer", "description": "incident/project id (list_projects); omit = current"},
           "reason": {"type": "string"}},
   required=("title", "severity", "reason"), guard=_g_create_task,
   describe=lambda ctx, a: t("p_create_task", ctx.lang, title=a.get("title", "?"), sev=a.get("severity", 3)),
   facts=lambda ctx, a: {"request": ctx.request_text[:1000],
                         "site": prj.site(ctx.conn, int(a["site_id"])) if a.get("site_id") else None,
                         "open_tasks": [x["title"] for x in prj.tasks(ctx.conn, ctx.project_id, open_only=True)][:20]}
   )(_a_create_task)


# ---- assign_shift / swap_shift / relieve_person
def _g_assign_shift(ctx: ToolContext, a: dict) -> list[str]:
    sh = fat.shift(ctx.conn, _int(a.get("shift_id"), "shift_id"))
    if not sh:
        return [f"shift {a.get('shift_id')} does not exist"]
    pid = _int(a.get("person_id"), "person_id")
    if any(x["person_id"] == pid for x in sh["assigned"]):
        return [t("err_already_assigned", ctx.lang)]
    v = []
    if len(sh["assigned"]) >= sh["headcount"]:
        v.append("shift is already fully staffed")
    chk = fat.check_assignment(ctx.conn, sh, pid)
    return v + [t("v_" + x, ctx.lang) for x in chk["violations"]]


def _f_shift(ctx: ToolContext, shift_id: int, person_ids: list[int]) -> dict:
    sh = fat.shift(ctx.conn, shift_id)
    out: dict[str, Any] = {"shift": {k: sh[k] for k in ("id", "title", "starts_at", "ends_at", "skill_code", "language",
                                                         "headcount", "site_name")},
                           "assigned_now": [x["full_name"] for x in sh["assigned"]], "people": {}}
    for pid in person_ids:
        chk = fat.check_assignment(ctx.conn, sh, pid)
        out["people"][str(pid)] = {"profile": _person_brief(ctx.conn, pid), "violations": chk["violations"],
                                   "fatigue_at_start": chk["at_start"], "after_shift": chk["projected"]}
    out["best_eligible"] = [{"person_id": c["person_id"], "name": c["name"], "score": c["score"]}
                            for c in fat.candidates_for_shift(ctx.conn, shift_id, limit=6) if c["eligible"]][:3]
    out["limits"] = {"max_hours_24h": fat.config.MAX_HOURS_24H, "max_continuous_h": fat.config.MAX_CONTINUOUS_H,
                     "fatigue_red": fat.config.FATIGUE_RED}
    return out


_w("assign_shift", domains=("people",), risk="medium",
   description="PROPOSE putting a person on a shift that has missing places.",
   params={"shift_id": {"type": "integer"}, "person_id": {"type": "integer"}, "reason": {"type": "string"}},
   required=("shift_id", "person_id", "reason"), guard=_g_assign_shift,
   describe=lambda ctx, a: t("p_assign_shift", ctx.lang, name=_name(ctx.conn, a.get("person_id")),
                             shift=(fat.shift(ctx.conn, int(a["shift_id"])) or {}).get("title", "?")),
   facts=lambda ctx, a: _f_shift(ctx, int(a["shift_id"]), [int(a["person_id"])])
   )(lambda ctx, a, actor: fat.assign(ctx.conn, int(a["shift_id"]), int(a["person_id"]), actor,
                                      by=actor.get("by"), reason=a.get("reason", "")))


def _g_swap(ctx: ToolContext, a: dict) -> list[str]:
    sh = fat.shift(ctx.conn, _int(a.get("shift_id"), "shift_id"))
    if not sh:
        return [f"shift {a.get('shift_id')} does not exist"]
    frm, to = _int(a.get("from_person_id"), "from_person_id"), _int(a.get("to_person_id"), "to_person_id")
    if not any(x["person_id"] == frm for x in sh["assigned"]):
        return [t("err_not_assigned", ctx.lang)]
    if any(x["person_id"] == to for x in sh["assigned"]):
        return [t("err_already_assigned", ctx.lang)]
    return [t("v_" + x, ctx.lang) for x in fat.check_assignment(ctx.conn, sh, to)["violations"]]


_w("swap_shift", domains=("people",), risk="medium",
   description="PROPOSE replacing a person on a shift with another (e.g. fatigue limits). Notifies both and staff.",
   params={"shift_id": {"type": "integer"}, "from_person_id": {"type": "integer"},
           "to_person_id": {"type": "integer"}, "reason": {"type": "string"}},
   required=("shift_id", "from_person_id", "to_person_id", "reason"), guard=_g_swap,
   describe=lambda ctx, a: t("p_swap_shift", ctx.lang, a=_name(ctx.conn, a.get("from_person_id")),
                             b=_name(ctx.conn, a.get("to_person_id")),
                             shift=(fat.shift(ctx.conn, int(a["shift_id"])) or {}).get("title", "?")),
   facts=lambda ctx, a: _f_shift(ctx, int(a["shift_id"]), [int(a["from_person_id"]), int(a["to_person_id"])])
   )(lambda ctx, a, actor: fat.swap(ctx.conn, int(a["shift_id"]), int(a["from_person_id"]), int(a["to_person_id"]),
                                    actor, reason=a.get("reason", ""), by=actor.get("by")))


def _g_relieve(ctx: ToolContext, a: dict) -> list[str]:
    pid = _int(a.get("person_id"), "person_id")
    if not fat.on_duty(ctx.conn, pid):            # checked in, or on a running shift (the schedule is the truth)
        return [t("err_not_on_duty", ctx.lang)]
    if a.get("replacement_person_id"):
        cur = fat.current_shift(ctx.conn, pid)
        if not cur:
            return ["person is on duty without a shift; assign the replacement to a shift instead"]
        sh = fat.shift(ctx.conn, cur)
        return [t("v_" + x, ctx.lang) for x in
                fat.check_assignment(ctx.conn, sh, int(a["replacement_person_id"]))["violations"]]
    return []


_w("relieve_person", domains=("people",), risk="medium",
   description="PROPOSE ordering a tired person off duty, optionally with a replacement for their current shift.",
   params={"person_id": {"type": "integer"}, "reason": {"type": "string"},
           "replacement_person_id": {"type": "integer"}},
   required=("person_id", "reason"), guard=_g_relieve,
   describe=lambda ctx, a: t("p_relieve", ctx.lang, name=_name(ctx.conn, a.get("person_id")),
                             repl=_name(ctx.conn, a["replacement_person_id"]) if a.get("replacement_person_id") else "—"),
   facts=lambda ctx, a: {"person": _person_brief(ctx.conn, int(a["person_id"])),
                         "fatigue": fat.fatigue(ctx.conn, int(a["person_id"])),
                         "replacement": _person_brief(ctx.conn, int(a["replacement_person_id"]))
                         if a.get("replacement_person_id") else None}
   )(lambda ctx, a, actor: fat.relieve(ctx.conn, int(a["person_id"]), actor, reason=a.get("reason", ""),
                                       replacement_id=int(a["replacement_person_id"])
                                       if a.get("replacement_person_id") else None, by=actor.get("by"),
                                       check_out_now=False))


# ---- call_out_volunteers (e.g. "we need at least 10 volunteers at ...")
def _target_project(ctx: ToolContext, a: dict) -> int | None:
    """Project a write goes to: an explicit active project_id from the agent, else the run's project."""
    if a.get("project_id"):
        pid = int(a["project_id"])
        if db.scalar(ctx.conn, "SELECT id FROM projects WHERE id = ? AND status = 'active'", (pid,)):
            return pid
        return None
    return ctx.project_id


def _window(a: dict) -> tuple[str, str]:
    start = db.utcnow() + timedelta(hours=float(a.get("starts_in_hours") or 0))
    end = start + timedelta(hours=float(a.get("duration_h") or 4))
    return db.ts(start), db.ts(end)


def _g_call_out(ctx: ToolContext, a: dict) -> list[str]:
    v = []
    count = _int(a.get("count"), "count")
    if not 1 <= count <= 50:
        v.append("count must be 1-50")
    if not (a.get("title") or "").strip():
        v.append(t("err_name_required", ctx.lang))
    if not 0 <= float(a.get("starts_in_hours") or 0) <= 48:
        v.append("start must be within 48 hours")
    if not 1 <= float(a.get("duration_h") or 4) <= 12:
        v.append("duration must be 1-12 hours")
    skill = ppl.skill_by_code(ctx.conn, a["skill_code"]) if a.get("skill_code") else None
    if a.get("skill_code") and not skill:
        v.append(f"unknown skill code {a['skill_code']}")
    if a.get("site_id") and not db.scalar(ctx.conn, "SELECT id FROM sites WHERE id = ?", (int(a["site_id"]),)):
        v.append(f"site {a['site_id']} does not exist")
    if not _target_project(ctx, a):
        v.append(f"project {a.get('project_id')} is not an active project" if a.get("project_id") else "no active project")
    if v:
        return v
    start, end = _window(a)
    eligible = [c for c in fat.candidates_for_window(ctx.conn, start, end, skill["id"] if skill else None,
                                                     a.get("language"), limit=200) if c["eligible"]]
    if not eligible:
        v.append("nobody is eligible for this call-out right now (skills or fatigue limits)")
    return v


def _f_call_out(ctx: ToolContext, a: dict) -> dict:
    start, end = _window(a)
    skill = ppl.skill_by_code(ctx.conn, a["skill_code"]) if a.get("skill_code") else None
    cands = fat.candidates_for_window(ctx.conn, start, end, skill["id"] if skill else None, a.get("language"),
                                      limit=200)
    eligible = [c for c in cands if c["eligible"]]
    return {"requested": a.get("count"), "eligible_now": len(eligible), "window_utc": [start, end],
            "would_be_called": [{"name": c["name"], "score": c["score"], "fatigue_at_start": (c["at_start"] or {}).get("score")}
                                for c in eligible[:int(a.get("count") or 0)]],
            "request": ctx.request_text[:800]}


def _a_call_out(ctx: ToolContext, a: dict, actor: dict) -> Any:
    start, end = _window(a)
    skill = ppl.skill_by_code(ctx.conn, a["skill_code"]) if a.get("skill_code") else None
    return fat.call_out(ctx.conn, _target_project(ctx, a), a["title"], int(a["count"]), start, end, actor,
                        skill_id=skill["id"] if skill else None, language=a.get("language"),
                        site_id=int(a["site_id"]) if a.get("site_id") else None, location=a.get("location", ""),
                        by=actor.get("by"))


_w("call_out_volunteers", domains=("people", "operations"), risk="medium",
   description="PROPOSE calling out N people for an incident: creates a shift and fills it with the best ELIGIBLE "
               "people (skills, fatigue limits checked by code), notifies them, reports any shortfall. Use when the "
               "user asks for a number of volunteers/people.",
   params={"title": {"type": "string", "description": "short job title, e.g. 'Search and rubble support'"},
           "count": {"type": "integer", "description": "people needed (1-50)"},
           "location": {"type": "string", "description": "free-text place, e.g. a street or building"},
           "skill_code": {"type": "string", "description": "required skill code, or omit"},
           "starts_in_hours": {"type": "number", "description": "0 = now"},
           "duration_h": {"type": "number", "description": "1-12, default 4"},
           "site_id": {"type": "integer"}, "language": {"type": "string"},
           "project_id": {"type": "integer", "description": "incident/project id (list_projects); omit = current"},
           "reason": {"type": "string"}},
   required=("title", "count", "reason"), guard=_g_call_out,
   describe=lambda ctx, a: t("p_call_out", ctx.lang, n=a.get("count"), title=a.get("title", "?"),
                             loc=a.get("location") or "—"),
   facts=_f_call_out)(_a_call_out)


# ---- notify_people
def _g_notify(ctx: ToolContext, a: dict) -> list[str]:
    ids = a.get("person_ids") or []
    if not isinstance(ids, list) or not ids:
        return ["person_ids must be a non-empty list"]
    if len(ids) > 30:
        return ["at most 30 recipients"]
    v = [f"person {p} does not exist" for p in ids if not db.scalar(ctx.conn, "SELECT id FROM people WHERE id = ?",
                                                                    (int(p),))]
    if not (a.get("message") or "").strip():
        v.append(t("err_text_required", ctx.lang))
    if len(a.get("message") or "") > 600:
        v.append("message longer than 600 characters")
    return v


def _a_notify(ctx: ToolContext, a: dict, actor: dict) -> Any:
    ids = [int(p) for p in a["person_ids"]]
    level = a.get("level") if a.get("level") in ("info", "warning", "critical") else "info"
    log_id = logbook.add(ctx.conn, "ai", f"Powiadomienie do: {', '.join(_name(ctx.conn, p) for p in ids)} — "
                                         f"{a.get('title', '')}: {a['message']}", project_id=ctx.project_id,
                         actor_id=actor.get("id"), actor_label=actor.get("full_name"))
    notify.send_text(ctx.conn, ids, a.get("title") or "Łącznik", a["message"], level=level, log_id=log_id)
    return log_id


_w("notify_people", domains=("all",), risk="low",
   description="PROPOSE sending a short in-app notification to specific people (their phones on the local network).",
   params={"person_ids": {"type": "array", "items": {"type": "integer"}}, "title": {"type": "string"},
           "message": {"type": "string"}, "level": {"type": "string", "enum": ["info", "warning", "critical"]},
           "reason": {"type": "string"}},
   required=("person_ids", "title", "message", "reason"), guard=_g_notify,
   describe=lambda ctx, a: t("p_notify", ctx.lang, n=len(a.get("person_ids") or []), title=a.get("title", "")),
   facts=lambda ctx, a: {"recipients": [_person_brief(ctx.conn, int(p)) for p in (a.get("person_ids") or [])][:30],
                         "message": a.get("message")}
   )(_a_notify)


# ---- reserve_stock
def _g_reserve(ctx: ToolContext, a: dict) -> list[str]:
    v: list[str] = []
    try:
        it = inv.item(ctx.conn, _int(a.get("item_id"), "item_id"))
    except ServiceError as e:
        return [str(e)]
    wid, sid = _int(a.get("warehouse_id"), "warehouse_id"), _int(a.get("site_id"), "site_id")
    if not db.scalar(ctx.conn, "SELECT id FROM warehouses WHERE id = ?", (wid,)):
        return [f"warehouse {wid} does not exist"]
    if not db.scalar(ctx.conn, "SELECT id FROM sites WHERE id = ?", (sid,)):
        return [f"site {sid} does not exist"]
    qty = float(a.get("qty") or 0)
    if qty <= 0:
        v.append(t("err_qty_positive", ctx.lang))
    avail = inv.available(ctx.conn, it["id"], "warehouse", wid)
    if qty > avail + 1e-9:
        v.append(t("err_insufficient", ctx.lang, avail=inv._fmt(max(avail, 0)), unit=it["unit"], item=it["name"]))
    if db.scalar(ctx.conn, "SELECT id FROM reservations WHERE item_id = ? AND site_id = ? AND status = 'active'",
                 (it["id"], sid)):
        v.append("an active reservation of this item for this site already exists")
    fc = next((f for f in inv.forecast_site(ctx.conn, sid) if f["item_id"] == it["id"]), None)
    if fc and fc["rate_per_h"] > 0 and qty > max(3 * fc["rate_per_h"] * 24, 1):
        v.append(f"quantity is more than 3 days of use ({inv._fmt(3 * fc['rate_per_h'] * 24)} {it['unit']})")
    if not 1 <= int(a.get("priority") or 3) <= 5:
        v.append("priority must be 1-5")
    return v


def _a_reserve(ctx: ToolContext, a: dict, actor: dict) -> Any:
    needed = db.ts(db.utcnow() + timedelta(hours=float(a["needed_in_hours"]))) if a.get("needed_in_hours") else None
    return inv.create_reservation(ctx.conn, int(a["item_id"]), float(a["qty"]), int(a["warehouse_id"]), actor,
                                  site_id=int(a["site_id"]), priority=int(a.get("priority") or 3), needed_by=needed,
                                  by=actor.get("by"))


def _d_reserve(ctx: ToolContext, a: dict) -> str:
    it = db.row(ctx.conn, "SELECT name, unit FROM items WHERE id = ?", (int(a.get("item_id") or 0),)) or \
        {"name": "?", "unit": ""}
    return t("p_reserve", ctx.lang, qty=a.get("qty"), unit=it["unit"], item=it["name"],
             src=inv.location_name(ctx.conn, "warehouse", int(a.get("warehouse_id") or 0)),
             dst=inv.location_name(ctx.conn, "site", int(a.get("site_id") or 0)), prio=a.get("priority", 3))


_w("reserve_stock", domains=("logistics",), risk="medium",
   description="PROPOSE reserving warehouse stock for a site (a plan; the physical transfer is confirmed by staff).",
   params={"item_id": {"type": "integer"}, "qty": {"type": "number"}, "warehouse_id": {"type": "integer"},
           "site_id": {"type": "integer"}, "priority": {"type": "integer", "description": "1-5, 5 most urgent"},
           "needed_in_hours": {"type": "number"}, "reason": {"type": "string"}},
   required=("item_id", "qty", "warehouse_id", "site_id", "priority", "reason"), guard=_g_reserve,
   describe=_d_reserve,
   facts=lambda ctx, a: {"forecast": next((f for f in inv.forecast_site(ctx.conn, int(a["site_id"]))
                                           if f["item_id"] == int(a["item_id"])), None),
                         "warehouse_available": inv.available(ctx.conn, int(a["item_id"]), "warehouse",
                                                              int(a["warehouse_id"])),
                         "allocation": inv.allocation_plan(ctx.conn, int(a["item_id"]), int(a["warehouse_id"]))}
   )(_a_reserve)


# ---- add_status_update
def _g_status(ctx: ToolContext, a: dict) -> list[str]:
    text = (a.get("text") or "").strip()
    if not text:
        return [t("err_text_required", ctx.lang)]
    if len(text) > 600:
        return ["status text longer than 600 characters"]
    if not ctx.project_id:
        return ["no active project"]
    return []


_w("add_status_update", domains=("operations", "reports"), risk="low",
   description="PROPOSE a short project status update (marked as AI-written). Only facts from tools.",
   params={"text": {"type": "string"}, "level": {"type": "string", "enum": ["info", "warning", "critical"]},
           "reason": {"type": "string"}},
   required=("text", "reason"), guard=_g_status,
   describe=lambda ctx, a: t("p_status", ctx.lang, text=(a.get("text") or "")[:120]),
   facts=lambda ctx, a: {"recent_log": _project_log(ctx, {"since_hours": 24, "limit": 25}),
                         "situation": situation.for_ai(ctx.conn, ctx.project_id, "en")["counts"]}
   )(lambda ctx, a, actor: prj.add_status_update(ctx.conn, ctx.project_id, "[AI] " + a["text"].strip(), actor,
                                                 level=a.get("level") or "info"))


# ---- schedule_training (closes skill gaps, or any training a supervisor asks for)
HUMAN_SOURCES = ("chat", "acp", "mcp")


def _g_training(ctx: ToolContext, a: dict) -> list[str]:
    skill = ppl.skill_by_code(ctx.conn, a["skill_code"]) if a.get("skill_code") else None
    if a.get("skill_code") and not skill:
        return [f"unknown skill code {a.get('skill_code')}"]
    title = (a.get("title") or (skill or {}).get("name") or "").strip()
    if not title:
        return [t("err_name_required", ctx.lang)]
    v = []
    hours = float(a.get("starts_in_hours") if a.get("starts_in_hours") is not None else 24)
    human = ctx.source in HUMAN_SOURCES
    if not (0 if human else 2) <= hours <= 168:
        v.append("start must be within 168 hours from now" if human else "start must be between 2 and 168 hours from now")
    if human:   # a person asked for this training: only an identical planned one is a duplicate
        if db.scalar(ctx.conn, "SELECT id FROM trainings WHERE lower(title) = lower(?) AND status = 'planned'", (title,)):
            v.append(f"a training “{title}” is already planned")
    elif skill:  # the autopilot must not stack trainings for the same skill gap
        soon = db.ts(db.utcnow() + timedelta(hours=72))
        if db.scalar(ctx.conn, "SELECT id FROM trainings WHERE skill_id = ? AND status = 'planned' AND starts_at <= ?",
                     (skill["id"], soon)):
            v.append("a training for this skill is already planned in the next 72 h")
    if a.get("instructor_id") and skill and ppl.skill_level(ctx.conn, int(a["instructor_id"]), skill["id"]) < 2:
        v.append("instructor needs this skill at level 2 or higher")
    return v


def _a_training(ctx: ToolContext, a: dict, actor: dict) -> Any:
    skill = ppl.skill_by_code(ctx.conn, a["skill_code"]) if a.get("skill_code") else None
    hours = float(a.get("starts_in_hours") if a.get("starts_in_hours") is not None else 24)
    return ppl.create_training(ctx.conn, {
        "title": a.get("title") or skill["name"], "skill_id": skill["id"] if skill else None, "skill_level": 1,
        "starts_at": db.ts(db.utcnow() + timedelta(hours=hours)),
        "duration_h": a.get("duration_h") or 1, "capacity": a.get("capacity") or 10,
        "instructor_id": a.get("instructor_id"), "location": a.get("location"),
        "description": "[AI] " + (a.get("reason") or "")}, actor)


_w("schedule_training", domains=("people",), risk="medium",
   description="PROPOSE a training: one a supervisor asks for, or a short one to close a skill gap (e.g. no eligible "
               "first-aid people). Passing grants its skill, if it has one. Staff later marks who passed.",
   params={"skill_code": {"type": "string", "description": "skill it grants; omit if none"},
           "title": {"type": "string"}, "starts_in_hours": {"type": "number", "description": "default 24"},
           "duration_h": {"type": "number"}, "capacity": {"type": "integer"}, "instructor_id": {"type": "integer"},
           "location": {"type": "string"}, "reason": {"type": "string"}},
   required=("reason",), guard=_g_training,
   describe=lambda ctx, a: t("p_training", ctx.lang, title=a.get("title") or a.get("skill_code", "?"),
                             hours=a.get("starts_in_hours") if a.get("starts_in_hours") is not None else 24),
   facts=lambda ctx, a: {"request": ctx.request_text[:800], "trainings": _list_trainings(ctx, {}),
                         "people_with_skill": len(ppl.list_people(ctx.conn, skill_code=a.get("skill_code")))
                         if a.get("skill_code") else None}
   )(_a_training)


# ---- record_occupancy (only from a human report in chat/IDE)
def _g_occupancy(ctx: ToolContext, a: dict) -> list[str]:
    if ctx.source not in ("chat", "acp", "mcp"):
        return ["occupancy can only be recorded from a human report"]
    s = db.row(ctx.conn, "SELECT * FROM sites WHERE id = ?", (_int(a.get("site_id"), "site_id"),))
    if not s:
        return [f"site {a.get('site_id')} does not exist"]
    occ = _int(a.get("occupancy"), "occupancy")
    v = []
    vul = a.get("vulnerable")
    if occ < 0 or (vul is not None and not 0 <= int(vul) <= occ):
        v.append(t("err_occupancy", ctx.lang))
    if occ > 2 * s["capacity"]:
        v.append("occupancy is more than twice the capacity")
    if str(occ) not in ctx.request_text:
        v.append(f"the number {occ} does not appear in the human report")
    return v


_w("record_occupancy", domains=("operations",), risk="medium", min_role="volunteer",
   description="PROPOSE recording a site's occupancy that a human just reported in this conversation.",
   params={"site_id": {"type": "integer"}, "occupancy": {"type": "integer"}, "vulnerable": {"type": "integer"},
           "note": {"type": "string"}, "reason": {"type": "string"}},
   required=("site_id", "occupancy", "reason"), guard=_g_occupancy,
   describe=lambda ctx, a: t("p_occupancy", ctx.lang, site=(prj.site(ctx.conn, int(a["site_id"])) or {}).get("name", "?"),
                             occ=a.get("occupancy")),
   facts=lambda ctx, a: {"human_report": ctx.request_text[:1000], "site": prj.site(ctx.conn, int(a["site_id"]))}
   )(lambda ctx, a, actor: prj.record_occupancy(ctx.conn, int(a["site_id"]), int(a["occupancy"]), actor,
                                                vulnerable=int(a["vulnerable"]) if a.get("vulnerable") is not None
                                                else None, note=a.get("note", "")))


# ---- activate_shelter
def _g_activate(ctx: ToolContext, a: dict) -> list[str]:
    sid = str(a.get("shelter_id") or "").strip().upper()
    if not shl.get(ctx.conn, sid):
        return [t("err_shelter_unknown", ctx.lang, id=sid)]
    v = []
    if db.scalar(ctx.conn, "SELECT id FROM sites WHERE shelter_id = ? AND project_id = ? AND status != 'closed'",
                 (sid, ctx.project_id)):
        v.append(t("err_shelter_active", ctx.lang))
    cap = int(a.get("capacity") or 0)
    if not 1 <= cap <= 5000:
        v.append(t("err_capacity", ctx.lang))
    if a.get("team_id") and not db.scalar(ctx.conn, "SELECT id FROM teams WHERE id = ?", (int(a["team_id"]),)):
        v.append(f"team {a['team_id']} does not exist")
    return v


_w("activate_shelter", domains=("operations",), risk="high",
   description="PROPOSE opening an official PSP refuge point as a project site (capacity must be stated; PSP data "
               "has none). Always needs human approval.",
   params={"shelter_id": {"type": "string"}, "capacity": {"type": "integer"}, "team_id": {"type": "integer"},
           "name": {"type": "string"}, "reason": {"type": "string"}},
   required=("shelter_id", "capacity", "reason"), guard=_g_activate,
   describe=lambda ctx, a: t("p_activate", ctx.lang, id=a.get("shelter_id"), cap=a.get("capacity")),
   facts=lambda ctx, a: {"shelter": shl.get(ctx.conn, str(a.get("shelter_id") or "").upper()),
                         "open_sites": [{"name": s["name"], "occupancy": s["occupancy"], "capacity": s["capacity"]}
                                        for s in prj.sites(ctx.conn, ctx.project_id, open_only=True)]}
   )(lambda ctx, a, actor: prj.activate_shelter(ctx.conn, ctx.project_id, str(a["shelter_id"]).upper(), actor,
                                                capacity=int(a["capacity"]), name=a.get("name"),
                                                team_id=int(a["team_id"]) if a.get("team_id") else None))


@tool(name="list_projects", domains=("all",), kind="read",
      description="Active incidents (each incident is its own project): id, name, place, supervisors, open tasks. "
                  "Check this before opening a new incident.",
      params={}, required=())
def _list_projects(ctx: ToolContext, a: dict) -> Any:
    return [{"id": p["id"], "name": p["name"], "place": p.get("area"), "supervisors": p.get("supervisor_names"),
             "open_tasks": p["open_tasks"], "current": p["id"] == ctx.project_id, "since": local(p["starts_at"])}
            for p in prj.projects(ctx.conn, "active")]


# ---- open_incident (one proposal = project + incident task + supplies task + volunteer call-out)
def _g_open_incident(ctx: ToolContext, a: dict) -> list[str]:
    from ..services import incidents
    v = []
    name = (a.get("name") or "").strip()
    if not name:
        v.append(t("err_name_required", ctx.lang))
    if not 1 <= int(a.get("severity") or 4) <= 5:
        v.append("severity must be 1-5")
    if not 0 <= int(a.get("volunteers_needed") or 0) <= 50:
        v.append("volunteers_needed must be 0-50")
    if not 1 <= float(a.get("duration_h") or 4) <= 12:
        v.append("duration must be 1-12 hours")
    if not 0 <= int(a.get("people_affected") or 0) <= 100000:
        v.append("people_affected out of range")
    if a.get("skill_code") and not ppl.skill_by_code(ctx.conn, a["skill_code"]):
        v.append(f"unknown skill code {a['skill_code']}")
    for sid in a.get("supervisor_ids") or []:
        r = db.row(ctx.conn, "SELECT role, active FROM people WHERE id = ?", (int(sid),))
        if not r or r["role"] != "supervisor" or not r["active"]:
            v.append(f"person {sid} is not an active supervisor")
    if not isinstance(a.get("supplies") or [], list):
        v.append("supplies must be a list of strings")
    dup = incidents.find_open(ctx.conn, name, a.get("location") or "")
    if dup:
        v.append(f"incident already open as project #{dup['id']} “{dup['name']}”: add tasks there (project_id)")
    if not (a.get("supervisor_ids") or (ctx.actor.get("role") == "supervisor" and ctx.actor.get("id"))
            or prj.least_loaded_supervisor(ctx.conn)):
        v.append("no active supervisor to lead the incident")
    return v


def _f_open_incident(ctx: ToolContext, a: dict) -> dict:
    start = db.utcnow()
    end = start + timedelta(hours=float(a.get("duration_h") or 4))
    skill = ppl.skill_by_code(ctx.conn, a["skill_code"]) if a.get("skill_code") else None
    eligible = [c for c in fat.candidates_for_window(ctx.conn, db.ts(start), db.ts(end), skill["id"] if skill else None,
                                                     None, limit=200) if c["eligible"]]
    return {"request": ctx.request_text[:1200],
            "active_projects": [{"id": p["id"], "name": p["name"], "place": p.get("area")}
                                for p in prj.projects(ctx.conn, "active")],
            "requested_by": {"name": ctx.actor.get("full_name"), "role": ctx.actor.get("role")},
            "volunteers_eligible_now": len(eligible)}


def _a_open_incident(ctx: ToolContext, a: dict, actor: dict) -> Any:
    from ..services import incidents
    res = incidents.open_incident(ctx.conn, a, actor, requester=ctx.actor, by=actor.get("by"))
    session = db.scalar(ctx.conn, "SELECT session_id FROM ai_runs WHERE run_id = ?", (ctx.run_id,)) if ctx.run_id else None
    if session:  # follow-up messages in the same chat go to the new incident
        with db.tx(ctx.conn):
            db.set_setting(ctx.conn, f"session_project:{session}", str(res["project_id"]))
    return res


_w("open_incident", domains=("operations",), risk="medium", min_role="volunteer",
   description="PROPOSE opening a NEW incident as its own project, in one step: project + supervisors, the incident "
               "task, one supply-delivery task listing every requested item, and a volunteer call-out (only eligible, "
               "rested people). Use for an incident at a place that has no active project (check list_projects). "
               "Do not also call create_task or call_out_volunteers for the same incident.",
   params={"name": {"type": "string", "description": "short incident name, e.g. 'Pożar — The Tide (Wola)'"},
           "location": {"type": "string", "description": "place / address"},
           "description": {"type": "string", "description": "what happened; mark unconfirmed numbers as unconfirmed"},
           "severity": {"type": "integer", "description": "1-5 (5 = lives at risk)"},
           "people_affected": {"type": "integer"}, "missing_unconfirmed": {"type": "integer"},
           "vulnerable": {"type": "boolean"},
           "volunteers_needed": {"type": "integer", "description": "0-50; 0 = no call-out"},
           "skill_code": {"type": "string", "description": "skill the volunteers need, or omit"},
           "duration_h": {"type": "number", "description": "call-out length, 1-12 h (default 4)"},
           "supplies": {"type": "array", "items": {"type": "string"},
                        "description": "each item with quantity, e.g. 'drinking water: 30 l'"},
           "supervisor_ids": {"type": "array", "items": {"type": "integer"},
                              "description": "supervisors to lead it; omit = the requesting supervisor or the least busy"},
           "reason": {"type": "string"}},
   required=("name", "location", "severity", "reason"), guard=_g_open_incident,
   describe=lambda ctx, a: t("p_open_incident", ctx.lang, name=a.get("name", "?"), loc=a.get("location") or "—",
                             n=int(a.get("volunteers_needed") or 0), s=len(a.get("supplies") or [])),
   facts=_f_open_incident)(_a_open_incident)


def run_read(ctx: ToolContext, name: str, args: dict) -> Any:
    tl = REGISTRY.get(name)
    if not tl or tl.kind != "read":
        raise ServiceError(f"unknown read tool {name}")
    return tl.fn(ctx, args)


def ceil_qty(x: float) -> float:
    return float(math.ceil(x))


# supervisor tools (onboarding, records, logistics facts): registered on import
from . import tools_admin  # noqa: E402  (import at the end: it uses the helpers above)
ADMIN_TOOLS_MODULE = tools_admin
