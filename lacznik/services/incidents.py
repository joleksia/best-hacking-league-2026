"""Incidents: every incident is its own project (local use, so "situation" and "incident" are one thing).

open_incident() does in one step what a coordinator does when a new report comes in: create the
project with its supervisors, record the incident as a task (unconfirmed numbers stay marked as
unconfirmed), create one delivery task listing every requested supply, and call out volunteers
(only eligible, rested people; supervisors are told if the call-out is short).
"""
from __future__ import annotations

import sqlite3
from datetime import timedelta

from .. import db
from ..i18n import t
from . import ServiceError, notify
from . import fatigue as fat
from . import people as ppl
from . import projects as prj


def find_open(conn: sqlite3.Connection, name: str, location: str = "") -> dict | None:
    """An active project that is clearly the same incident: same name, or same place (exact, case-
    insensitive). Deliberately strict, so separate incidents are never merged by accident."""
    n, loc = name.strip().lower(), location.strip().lower()
    for p in prj.projects(conn, "active"):
        if (n and n == p["name"].strip().lower()) or (len(loc) >= 6 and loc == (p.get("area") or "").strip().lower()):
            return p
    return None


def open_incident(conn: sqlite3.Connection, data: dict, actor: dict, *, requester: dict | None = None,
                  by: str | None = None) -> dict:
    lang = ppl.actor_lang(actor)
    ppl.require_supervisor(actor, lang)
    name = (data.get("name") or "").strip()[:120]
    if not name:
        raise ServiceError(t("err_name_required", lang))
    location = (data.get("location") or "").strip()[:200]
    severity = max(1, min(5, int(data.get("severity") or 4)))
    affected = max(0, int(data.get("people_affected") or 0))
    sup_ids = [int(x) for x in data.get("supervisor_ids") or []]
    if not sup_ids and requester and requester.get("role") == "supervisor" and requester.get("id"):
        sup_ids = [int(requester["id"])]
    if not sup_ids and actor.get("id"):
        sup_ids = [int(actor["id"])]
    if not sup_ids:
        lead = prj.least_loaded_supervisor(conn)
        sup_ids = [lead] if lead else []
    desc = (data.get("description") or "").strip()
    if data.get("missing_unconfirmed"):
        desc += t("inc_missing", "pl", n=int(data["missing_unconfirmed"]))
    pid = prj.create_project(conn, {"name": name, "area": location or None, "description": desc or None,
                                    "lead_id": sup_ids[0] if sup_ids else None, "supervisor_ids": sup_ids[1:]},
                             actor)
    task_ids = [prj.create_task(conn, {"project_id": pid, "title": t("inc_task", "pl", name=name),
                                       "description": desc or None, "severity": severity, "people_affected": affected,
                                       "vulnerable": bool(data.get("vulnerable"))}, actor)]
    supplies = [str(x).strip() for x in data.get("supplies") or [] if str(x).strip()]
    if supplies:
        task_ids.append(prj.create_task(conn, {"project_id": pid, "title": t("inc_supplies", "pl", place=location or name),
                                               "description": "; ".join(supplies), "severity": max(3, severity - 1),
                                               "people_affected": affected}, actor))
    call = None
    count = int(data.get("volunteers_needed") or 0)
    if count > 0:
        skill = ppl.skill_by_code(conn, data["skill_code"]) if data.get("skill_code") else None
        start = db.utcnow()
        end = start + timedelta(hours=max(1, min(12, float(data.get("duration_h") or 4))))
        call = fat.call_out(conn, pid, t("inc_callout", "pl", name=name), count, db.ts(start), db.ts(end), actor,
                            skill_id=skill["id"] if skill else None, location=location, by=by)
    notify.send(conn, sup_ids, "n_incident_opened", level="critical", link=f"/projects/{pid}", name=name,
                place=location or "-")
    return {"project_id": pid, "task_ids": task_ids, "call_out": call, "supervisor_ids": sup_ids}
