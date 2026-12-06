"""One computed situation picture, used by the dashboard, the autopilot and the AI agents.
Numbers here are computed by code from the database; models only read them."""
from __future__ import annotations

import sqlite3
from datetime import timedelta

from .. import config, db
from ..i18n import t
from . import fatigue as fat
from . import inventory as inv
from . import projects as prj


def alerts(conn: sqlite3.Connection, project_id: int | None = None) -> list[dict]:
    out: list[dict] = []
    # fatigue problems with a proposed fix
    for issue in fat.watch(conn):
        if issue["kind"] == "swap":
            out.append({"level": "critical" if "hours_24h" in issue["violations"] or "fatigue_red" in issue["violations"]
                        else "warning", "kind": "fatigue_swap", "key": "a_fatigue_swap",
                        "kw": {"name": issue["person"], "shift": issue["shift"],
                               "score": issue["projected"]["score"] if issue["projected"] else "?",
                               "repl": issue["replacement"]["name"] if issue["replacement"] else "—"},
                        "link": f"/projects/{issue['project_id']}/shifts", "data": issue})
        else:
            out.append({"level": "critical", "kind": "fatigue_relieve", "key": "a_fatigue_relieve",
                        "kw": {"name": issue["person"], "score": issue["fatigue"]["score"],
                               "repl": issue["replacement"]["name"] if issue["replacement"] else "—"},
                        "link": f"/people/{issue['person_id']}", "data": issue})
    # stock forecasts per open site
    for s in prj.sites(conn, project_id, open_only=True):
        for f in inv.forecast_site(conn, s["id"]):
            if f["status"] not in ("critical", "low"):
                continue
            covered = f["incoming"] > 0 and f["need_for_24h"] <= 0
            if covered:  # a reservation covers the next 24 h: staff must confirm the delivery
                out.append({"level": "info", "kind": "stock_incoming", "key": "a_stock_incoming",
                            "kw": {"site": s["name"], "item": f["item"], "hours": f["hours_left"],
                                   "incoming": inv._fmt(f["incoming"]), "unit": f["unit"]},
                            "link": "/logistics", "data": {"site_id": s["id"], **f}})
                continue
            out.append({"level": "critical" if f["status"] == "critical" else "warning", "kind": "stock",
                        "key": "a_stock", "kw": {"site": s["name"], "item": f["item"], "hours": f["hours_left"],
                                                 "need": f["need_for_24h"], "unit": f["unit"]},
                        "link": "/logistics", "data": {"site_id": s["id"], **f}})
        if s["capacity"] and s["occupancy"] >= 0.9 * s["capacity"]:
            out.append({"level": "warning", "kind": "site_full", "key": "a_site_full",
                        "kw": {"site": s["name"], "occ": s["occupancy"], "cap": s["capacity"]},
                        "link": "/map", "data": {"site_id": s["id"]}})
    for lot in inv.expiring(conn):
        out.append({"level": "warning" if not lot["expired"] else "critical", "kind": "expiry",
                    "key": "a_expired" if lot["expired"] else "a_expiring",
                    "kw": {"item": lot["item_name"], "qty": inv._fmt(lot["qty"]), "unit": lot["unit"],
                           "loc": lot["location_name"], "days": lot["days_left"]},
                    "link": "/logistics", "data": {"lot_id": lot["id"]}})
    for a in inv.assets(conn, project_id):
        if a["low"]:
            out.append({"level": "critical" if a["runtime_h"] < 3 else "warning", "kind": "generator",
                        "key": "a_generator", "kw": {"asset": a["name"], "hours": a["runtime_h"],
                                                     "loc": a["location_name"]},
                        "link": "/logistics", "data": {"asset_id": a["id"]}})
    for x in prj.tasks(conn, project_id, open_only=True):
        if x["status"] == "open" and x["priority"] >= 16:
            out.append({"level": "warning", "kind": "task_unassigned", "key": "a_task_unassigned",
                        "kw": {"id": x["id"], "title": x["title"], "prio": x["priority"]},
                        "link": f"/projects/{x['project_id']}", "data": {"task_id": x["id"]}})
    pending = db.scalar(conn, "SELECT COUNT(*) FROM certificates WHERE status = 'pending'") or 0
    if pending:
        out.append({"level": "info", "kind": "certs", "key": "a_certs_pending", "kw": {"n": pending},
                    "link": "/people?cert=pending", "data": {}})
    soon = db.ts(db.utcnow() + timedelta(days=14))
    for r in db.rows(conn, """SELECT p.full_name, s.name, ps.expires_at, p.id FROM person_skills ps
                              JOIN people p ON p.id = ps.person_id JOIN skills s ON s.id = ps.skill_id
                              WHERE ps.expires_at IS NOT NULL AND ps.expires_at > ? AND ps.expires_at <= ?""",
                     (db.ts(), soon)):
        out.append({"level": "info", "kind": "skill_expiring", "key": "a_skill_expiring",
                    "kw": {"name": r["full_name"], "skill": r["name"], "date": r["expires_at"][:10]},
                    "link": f"/people/{r['id']}", "data": {}})
    proposals = db.scalar(conn, "SELECT COUNT(*) FROM proposals WHERE status = 'pending'") or 0
    if proposals:
        out.append({"level": "warning", "kind": "approvals", "key": "a_approvals", "kw": {"n": proposals},
                    "link": "/approvals", "data": {}})
    order = {"critical": 0, "warning": 1, "info": 2}
    out.sort(key=lambda a: order[a["level"]])
    return out


def render(alert: dict, lang: str) -> str:
    return t(alert["key"], lang, **alert["kw"])


def counts(conn: sqlite3.Connection, project_id: int | None = None) -> dict:
    sites = prj.sites(conn, project_id, open_only=True)
    return {
        "on_duty": db.scalar(conn, "SELECT COUNT(*) FROM people WHERE active = 1 AND status = 'on_shift'") or 0,
        "available": db.scalar(conn, "SELECT COUNT(*) FROM people WHERE active = 1 AND status = 'available' "
                                     "AND role = 'volunteer'") or 0,
        "people": db.scalar(conn, "SELECT COUNT(*) FROM people WHERE active = 1") or 0,
        "sites": len(sites),
        "occupancy": sum(s["occupancy"] for s in sites),
        "capacity": sum(s["capacity"] for s in sites),
        "vulnerable": sum(s["vulnerable"] for s in sites),
        "open_tasks": len(prj.tasks(conn, project_id, open_only=True)),
    }


def for_ai(conn: sqlite3.Connection, project_id: int | None = None, lang: str = "en") -> dict:
    """Compact, model-friendly picture. No personal contact or health data."""
    al = alerts(conn, project_id)
    return {
        "now_utc": db.ts(),
        "counts": counts(conn, project_id),
        "alerts": [{"level": a["level"], "kind": a["kind"], "text": render(a, lang)} for a in al[:25]],
        "limits": {"max_hours_24h": config.MAX_HOURS_24H, "max_continuous_h": config.MAX_CONTINUOUS_H,
                   "fatigue_red": config.FATIGUE_RED, "stock_critical_h": config.STOCK_CRITICAL_H},
    }
