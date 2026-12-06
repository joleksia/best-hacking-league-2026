"""Deterministic planner: the same kinds of proposals the agents make, from fixed rules.

Used by the autopilot when no model is reachable (Wi-Fi off, cloud down, no local model)
and as hints for the planner model when it is. Every rule proposal still goes through the
guard; nothing here writes to the database directly.
"""
from __future__ import annotations

import math
import sqlite3


from .. import db
from ..i18n import local, t
from ..services import fatigue as fat
from ..services import inventory as inv
from ..services import notify
from ..services import people as ppl
from ..services import projects as prj
from ..services import shelters as shl
from ..services import situation


def plan(conn: sqlite3.Connection, project_id: int | None) -> list[dict]:
    """Return proposals as dicts {tool, args, rationale}. The staffing part follows the decision tree in
    docs/DECISION_TREE.md: relieve red people (with a replacement), swap people who would break a limit,
    fill short shifts with the best eligible volunteers, and ask supervisors for more volunteers when
    nobody eligible is left."""
    out: list[dict] = []
    default_pid = prj.default_project_id(conn)
    sups = notify.supervisor_ids(conn, project_id)
    # 1) fatigue: swap or relieve with the best eligible replacement
    for issue in fat.watch(conn):
        if (issue.get("project_id") or default_pid) != project_id:
            continue
        if issue["kind"] == "swap" and issue["replacement"]:
            r = issue["replacement"]
            out.append({"tool": "swap_shift", "args": {
                "shift_id": issue["shift_id"], "from_person_id": issue["person_id"], "to_person_id": r["person_id"],
                "reason": f"{issue['person']}: {', '.join(t('v_' + v, 'pl') for v in issue['violations'])} "
                          f"(po dyżurze {issue['projected']['hours_24h']} h w 24 h). "
                          f"{r['name']} spełnia warunki, wynik {r['score']}."},
                "rationale": "rule: fatigue limits"})
        elif issue["kind"] == "relieve":
            args = {"person_id": issue["person_id"],
                    "reason": f"zmęczenie {issue['fatigue']['score']}% ({t('drv_' + issue['fatigue']['driver'], 'pl')})"}
            if issue["replacement"]:
                args["replacement_person_id"] = issue["replacement"]["person_id"]
            out.append({"tool": "relieve_person", "args": args, "rationale": "rule: red fatigue on duty"})
        elif issue["kind"] == "swap":
            out.append({"tool": "notify_people", "args": {
                "person_ids": sups, "level": "warning",
                "title": f"Potrzebny dodatkowy wolontariusz: {issue['shift']}",
                "message": f"{issue['person']} przekroczy limity ({', '.join(t('v_' + v, 'pl') for v in issue['violations'])}), "
                           "a nikt uprawniony nie jest wolny. Ściągnij dodatkowego wolontariusza albo skróć dyżur.",
                "reason": "brak uprawnionego zastępstwa"}, "rationale": "rule: fatigue without replacement"})
    # 1b) short shifts (running or starting soon): fill every missing place at once with the best total score
    #     (Hungarian assignment, decide.fill_shifts); ask supervisors for more volunteers for what is left
    from . import decide
    taken = {o["args"].get("to_person_id") or o["args"].get("replacement_person_id") for o in out}
    short_ids = decide.short_shifts(conn, project_id)
    assigned, shortfalls = decide.fill_shifts(conn, short_ids, "pl") if short_ids else ([], [])
    for a in assigned:
        if a["person_id"] in taken:
            continue
        out.append({"tool": "assign_shift", "args": {"shift_id": a["shift_id"], "person_id": a["person_id"],
                                                     "reason": a["why"][:500]},
                    "rationale": "rule: fill short shift (optimal assignment)"})
    now = db.utcnow()
    for sf in shortfalls:
        out.append({"tool": "notify_people", "args": {
            "person_ids": sups, "level": "critical" if sf["starts_at"] <= db.ts(now) else "warning",
            "title": f"Potrzeba {sf['missing']} wolontariuszy: {sf['title']}",
            "message": f"Dyżur od {local(sf['starts_at'], '%d.%m %H:%M')}: brakuje {sf['missing']} osób i nikt więcej "
                       f"nie spełnia warunków ({sf['why']}). Ściągnij dodatkowych wolontariuszy.",
            "reason": f"brakuje {sf['missing']} osób, brak uprawnionych kandydatów"}, "rationale": "rule: request volunteers"})
    # 2) supplies below 24 h at a site, no reservation yet -> reserve from the warehouse with most available
    if project_id:
        for s in prj.sites(conn, project_id, open_only=True):
            for f in inv.forecast_site(conn, s["id"]):
                if f["status"] not in ("critical", "low") or f["incoming"] > 0 or f["priority_class"] > 2:
                    continue
                best = max(((w, inv.available(conn, f["item_id"], "warehouse", w["id"])) for w in inv.warehouses(conn)),
                           key=lambda x: x[1], default=(None, 0))
                need = math.ceil(f["need_for_24h"])
                if best[0] is None or best[1] <= 0 or need <= 0:
                    continue
                out.append({"tool": "reserve_stock", "args": {
                    "item_id": f["item_id"], "qty": float(min(need, math.floor(best[1]))), "warehouse_id": best[0]["id"],
                    "site_id": s["id"], "priority": 5 if f["status"] == "critical" else 4, "needed_in_hours": 2,
                    "reason": f"{f['item']}: zapas na {f['hours_left']} h przy {s['occupancy']} osobach; "
                              f"rezerwacja pokrywa kolejne 24 h."}, "rationale": "rule: supply forecast"})
    # 3) urgent open tasks -> best eligible person
    for x in prj.tasks(conn, project_id, open_only=True):
        if x["status"] != "open" or x["priority"] < 16:
            continue
        cands = [c for c in prj.candidates_for_task(conn, x["id"], limit=5) if c["eligible"]]
        if cands:
            c = cands[0]
            out.append({"tool": "assign_task", "args": {
                "task_id": x["id"], "person_id": c["person_id"],
                "reason": f"priorytet {x['priority']}; {c['name']}: umiejętność L{c['skill_level']}, "
                          f"zmęczenie {c['fatigue']}%, otwarte zadania: {c['open_tasks']}."},
                "rationale": "rule: urgent task"})
        elif x["required_skill_id"]:
            skill = db.row(conn, "SELECT * FROM skills WHERE id = ?", (x["required_skill_id"],))
            out.append({"tool": "schedule_training", "args": {
                "skill_code": skill["code"], "title": f"{skill['name']} — szkolenie przyspieszone",
                "starts_in_hours": 4, "duration_h": 1, "capacity": 10,
                "reason": f"nikt uprawniony do zadania #{x['id']} ({skill['name']})"}, "rationale": "rule: skill gap"})
    # 4) nearly full site -> notify staff with nearby official refuge points
    for s in prj.sites(conn, project_id, open_only=True):
        if s["capacity"] and s["occupancy"] >= 0.9 * s["capacity"] and s["lat"] is not None:
            near = [p for p in shl.search(conn, near_lat=s["lat"], near_lon=s["lon"], radius_km=1.5, limit=6)
                    if p["id"] != s["shelter_id"]][:3]
            if near:
                out.append({"tool": "notify_people", "args": {
                    "person_ids": sups, "level": "warning",
                    "title": f"{s['name']}: {s['occupancy']}/{s['capacity']}",
                    "message": "Najbliższe punkty PSP: " + "; ".join(f"{p['address']} ({p['distance_km']} km, "
                                                                     f"{p['availability']}, {p['id']})" for p in near),
                    "reason": "miejsce prawie pełne"}, "rationale": "rule: overflow"})
    return out


def chat_answer(conn: sqlite3.Connection, project_id: int | None, lang: str, actor: dict) -> str:
    """What the assistant says when no model is reachable: a computed situation summary."""
    c = situation.counts(conn, project_id)
    lines = [t("rules_header", lang),
             t("rules_counts", lang, sites=c["sites"], occ=c["occupancy"], cap=c["capacity"], vul=c["vulnerable"],
               duty=c["on_duty"], avail=c["available"], tasks=c["open_tasks"])]
    alerts = situation.alerts(conn, project_id)
    if alerts:
        lines.append(t("rules_alerts", lang))
        for a in alerts[:8]:
            lines.append(f"- {situation.render(a, lang)}")
    if ppl.is_supervisor(actor):
        pend = db.scalar(conn, "SELECT COUNT(*) FROM proposals WHERE status = 'pending'") or 0
        lines.append(t("rules_pending", lang, n=pend))
    lines.append(t("rules_footer", lang))
    return "\n".join(lines)
