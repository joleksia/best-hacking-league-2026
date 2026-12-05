"""Proposal lifecycle: draft -> guard -> verifiers -> policy -> executed | pending | rejected | blocked.

Autonomy policy (setting 'autonomy', changeable by an admin):
  manual    nothing runs without a human
  assisted  low-risk actions run when verified; the rest waits for a human
  auto      low- and medium-risk actions run when verified; high risk always waits

"Verified" means: the guard passed AND both verifier models approved. If verifier models
are unreachable (offline), only proposals from the deterministic rule planner may run,
and only within the same risk limits, because their logic is fixed code checked by the
guard. Model-made proposals without verifiers always wait for a human.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import timedelta
from typing import Any

from .. import db, logbook
from ..i18n import t
from ..services import ServiceError
from ..services.people import SYSTEM_ACTOR
from . import verify
from .tools import REGISTRY, ToolContext
from .trace import maybe_step

RISK_ALLOWED = {"manual": set(), "assisted": {"low"}, "auto": {"low", "medium"}}


def autonomy(conn: sqlite3.Connection) -> str:
    v = db.get_setting(conn, "autonomy", "auto")
    return v if v in RISK_ALLOWED else "auto"


def _dedupe_key(tool: str, args: dict) -> str:
    clean = {k: v for k, v in args.items() if k not in ("reason", "note", "title", "message", "description")}
    return tool + ":" + json.dumps(clean, sort_keys=True, ensure_ascii=False, default=str)


def _safe(fn, *a, default: Any = None) -> Any:
    try:
        return fn(*a)
    except Exception as e:  # a broken describe/facts must never crash the pipeline
        return default if default is not None else f"({e})"


def guard(ctx: ToolContext, tool_name: str, args: dict) -> list[str]:
    tl = REGISTRY.get(tool_name)
    if not tl or tl.kind != "write":
        return [f"unknown action {tool_name}"]
    if tl.min_role == "staff" and ctx.actor.get("role") not in ("admin", "staff"):
        return [t("err_forbidden", ctx.lang)]
    missing = [r for r in tl.required if args.get(r) in (None, "", [])]
    if missing:
        return [f"missing arguments: {', '.join(missing)}"]
    try:
        return list(tl.guard(ctx, args)) if tl.guard else []
    except (ServiceError, ValueError, TypeError, KeyError) as e:
        return [str(e) or e.__class__.__name__]


def recent_duplicate(conn: sqlite3.Connection, key: str, hours: float = 6) -> dict | None:
    return db.row(conn, """SELECT * FROM proposals WHERE dedupe_key = ? AND status IN ('pending','executed','draft')
                           AND ts > ? ORDER BY id DESC LIMIT 1""",
                  (key, db.ts(db.utcnow() - timedelta(hours=hours))))


def create(ctx: ToolContext, tool_name: str, args: dict, rationale: str, source: str) -> dict:
    tl = REGISTRY.get(tool_name)
    risk = tl.risk if tl else "high"
    summary = _safe(tl.describe, ctx, args) if tl and tl.describe else tool_name
    violations = guard(ctx, tool_name, args)
    with db.tx(ctx.conn):
        pid = db.insert(ctx.conn, "proposals", {
            "run_id": ctx.run_id, "source": source, "actor_id": ctx.actor.get("id"), "tool": tool_name,
            "args": db.dumps(args), "summary": str(summary)[:400], "rationale": (rationale or "")[:2000],
            "risk": risk, "dedupe_key": _dedupe_key(tool_name, args), "guard": db.dumps(violations),
            "status": "blocked" if violations else "draft",
        })
    maybe_step(ctx.trace, "proposal", {"args": args, "reason": rationale or "", "summary": str(summary)[:400],
                                       "risk": risk, "guard": violations,
                                       "status": "blocked" if violations else "draft"},
               agent=source, tool=tool_name, proposal_id=pid)
    return get(ctx.conn, pid)


def get(conn: sqlite3.Connection, pid: int) -> dict | None:
    p = db.row(conn, "SELECT * FROM proposals WHERE id = ?", (pid,))
    if p:
        p["args_obj"] = json.loads(p["args"])
        p["guard_list"] = json.loads(p["guard"] or "[]")
        p["verdict_list"] = json.loads(p["verdicts"] or "[]")
        p["has_trace"] = bool(p["run_id"]) and bool(
            db.scalar(conn, "SELECT 1 FROM ai_runs WHERE run_id = ?", (p["run_id"],)))
    return p


def listing(conn: sqlite3.Connection, status: str | None = None, run_id: str | None = None,
            limit: int = 100) -> list[dict]:
    sql, params = "SELECT id FROM proposals WHERE 1=1", []
    if status:
        sql += " AND status = ?"
        params.append(status)
    if run_id:
        sql += " AND run_id = ?"
        params.append(run_id)
    return [get(conn, r["id"]) for r in db.rows(conn, sql + " ORDER BY id DESC LIMIT ?", [*params, limit])]


def verify_all(ctx: ToolContext, proposals: list[dict]) -> None:
    """Attach fresh DB facts and run both verifiers on all draft proposals of a run."""
    drafts = [p for p in proposals if p["status"] == "draft"]
    for p in drafts:
        tl = REGISTRY[p["tool"]]
        p["facts"] = _safe(tl.facts, ctx, p["args_obj"], default={}) if tl.facts else {}
    results = verify.review(ctx.request_text or "autopilot cycle", drafts)
    with db.tx(ctx.conn):
        for p in drafts:
            p["verdict_list"] = results.get(p["id"], [])
            ctx.conn.execute("UPDATE proposals SET verdicts = ? WHERE id = ?", (db.dumps(p["verdict_list"]), p["id"]))
    for p in drafts:
        maybe_step(ctx.trace, "verify", {"facts": p.get("facts") or {}, "verdicts": p["verdict_list"]},
                   agent=p["source"], tool=p["tool"], proposal_id=p["id"])


def decide_explained(conn: sqlite3.Connection, p: dict) -> tuple[str, str]:
    """('execute' | 'pending' | 'rejected' | 'blocked', rule code) for a guarded, verified proposal.
    The rule code (dr_*) is shown in the decision trace so a human can see which rule decided."""
    if p["guard_list"]:
        return "blocked", "dr_guard"
    mode = autonomy(conn)
    c = verify.tally(p["verdict_list"])
    if c["reject"] >= 2:
        return "rejected", "dr_both_reject"
    if c["reject"] or c["uncertain"]:
        return "pending", "dr_doubt"
    allowed = p["risk"] in RISK_ALLOWED[mode]
    if c["approve"] >= 2:
        return ("execute", "dr_verified") if allowed else ("pending", "dr_risk_needs_human")
    # verifiers unavailable (offline): only deterministic rule proposals may run, same risk limits
    if p["source"] == "rules" and c["answered"] == 0:
        return ("execute", "dr_rules_offline") if allowed else ("pending", "dr_risk_needs_human")
    if c["approve"] == 1 and c["answered"] == 1:
        return "pending", "dr_one_verifier"
    return "pending", "dr_no_verifiers"


def decide(conn: sqlite3.Connection, p: dict) -> str:
    return decide_explained(conn, p)[0]


def _exec_actor(p: dict, human: dict | None) -> dict:
    if human:
        return {**human, "is_ai": False, "full_name": f"{human['full_name']} (zatw. propozycji #{p['id']})",
                "by": f"{human['id']}:proposal:{p['id']}"}
    prefix = "Reguły" if p["source"] == "rules" else "Łącznik AI"
    return {**SYSTEM_ACTOR, "full_name": f"{prefix} (propozycja #{p['id']})", "by": f"{p['source']}:{p['id']}"}


def _verdict_text(p: dict) -> str:
    c = verify.tally(p["verdict_list"])
    if c["answered"] == 0:
        return "weryfikatory niedostępne (tryb reguł)" if p["source"] == "rules" else "weryfikatory niedostępne"
    return f"weryfikacja {c['approve']}/{len(p['verdict_list'])} za"


def execute(ctx: ToolContext, p: dict, human: dict | None = None) -> dict:
    """Run an approved proposal. The guard runs again because the situation may have changed."""
    violations = guard(ctx, p["tool"], p["args_obj"])
    if violations:
        with db.tx(ctx.conn):
            log_id = logbook.add(ctx.conn, "ai", f"Propozycja #{p['id']} ({p['tool']}) zablokowana przy wykonaniu: "
                                                 f"{'; '.join(violations)}", project_id=ctx.project_id)
            db.update(ctx.conn, "proposals", p["id"], {"status": "blocked", "guard": db.dumps(violations),
                                                        "log_id": log_id, "decided_at": db.ts()})
        return get(ctx.conn, p["id"])
    tl = REGISTRY[p["tool"]]
    actor = _exec_actor(p, human)
    try:
        result = tl.fn(ctx, p["args_obj"], actor)
        status, outcome = "executed", "wykonano"
    except Exception as e:  # record any failure on the proposal instead of crashing the run
        result, status, outcome = {"error": str(e)}, "failed", f"błąd: {e}"
    who = human["full_name"] if human else ("autonomia: " + autonomy(ctx.conn))
    log_id = logbook.add(ctx.conn, "ai", f"Propozycja #{p['id']} [{p['source']}] {p['summary']} — {_verdict_text(p)} "
                                         f"→ {outcome} ({who}).", project_id=ctx.project_id,
                         actor_id=human["id"] if human else None,
                         actor_label=human["full_name"] if human else "Łącznik AI",
                         data={"proposal": p["id"], "verdicts": p["verdict_list"]})
    with db.tx(ctx.conn):
        db.update(ctx.conn, "proposals", p["id"], {
            "status": status, "result": db.dumps(result), "log_id": log_id, "decided_at": db.ts(),
            "decided_by": str(human["id"]) if human else f"policy:{autonomy(ctx.conn)}"})
    return get(ctx.conn, p["id"])


def settle(ctx: ToolContext, proposals: list[dict]) -> list[dict]:
    """Apply the policy to verified proposals: execute, queue for a human, or reject."""
    out = []
    for p in proposals:
        if p["status"] != "draft":
            if p["status"] == "blocked":
                maybe_step(ctx.trace, "decision", {"decision": "blocked", "rule": "dr_guard",
                                                   "guard": p["guard_list"]},
                           agent=p["source"], tool=p["tool"], proposal_id=p["id"])
            if p["status"] == "blocked" and not p.get("log_id"):
                log_id = logbook.add(ctx.conn, "ai", f"Propozycja #{p['id']} ({p['tool']}) zablokowana przez reguły: "
                                                     f"{'; '.join(p['guard_list'])}", project_id=ctx.project_id)
                with db.tx(ctx.conn):
                    db.update(ctx.conn, "proposals", p["id"], {"log_id": log_id})
            out.append(get(ctx.conn, p["id"]))
            continue
        d, rule = decide_explained(ctx.conn, p)
        maybe_step(ctx.trace, "decision", {"decision": d, "rule": rule, "autonomy": autonomy(ctx.conn),
                                           "risk": p["risk"], "votes": verify.tally(p["verdict_list"])},
                   agent=p["source"], tool=p["tool"], proposal_id=p["id"])
        if d == "execute":
            out.append(execute(ctx, p))
            continue
        status = {"pending": "pending", "rejected": "rejected", "blocked": "blocked"}[d]
        log_id = logbook.add(ctx.conn, "ai", f"Propozycja #{p['id']} [{p['source']}] {p['summary']} — {_verdict_text(p)} "
                                             f"→ {'czeka na decyzję człowieka' if d == 'pending' else 'odrzucona'}.",
                             project_id=ctx.project_id, data={"proposal": p["id"], "verdicts": p["verdict_list"]})
        with db.tx(ctx.conn):
            db.update(ctx.conn, "proposals", p["id"], {"status": status, "log_id": log_id,
                                                        "decided_at": db.ts() if d == "rejected" else None,
                                                        "decided_by": "verifiers" if d == "rejected" else None})
        out.append(get(ctx.conn, p["id"]))
    return out


def approve(conn: sqlite3.Connection, pid: int, human: dict, lang: str = "pl") -> dict:
    p = get(conn, pid)
    if not p or p["status"] != "pending":
        raise ServiceError(t("err_proposal_closed", lang))
    if human.get("role") not in ("admin", "staff") or human.get("is_ai"):
        raise ServiceError(t("err_forbidden", lang))
    project_id = (db.scalar(conn, "SELECT project_id FROM ai_runs WHERE run_id = ?", (p["run_id"],))
                  if p["run_id"] else None) or \
        db.scalar(conn, "SELECT id FROM projects WHERE status = 'active' ORDER BY id LIMIT 1")
    ctx = ToolContext(conn=conn, actor=human, lang=lang, project_id=project_id, run_id=p["run_id"] or "",
                      source="chat")
    return execute(ctx, p, human=human)


def reject(conn: sqlite3.Connection, pid: int, human: dict, reason: str = "", lang: str = "pl") -> dict:
    p = get(conn, pid)
    if not p or p["status"] not in ("pending", "draft"):
        raise ServiceError(t("err_proposal_closed", lang))
    if human.get("role") not in ("admin", "staff"):
        raise ServiceError(t("err_forbidden", lang))
    log_id = logbook.add(conn, "ai", f"Propozycja #{pid} ({p['summary']}) odrzucona przez człowieka. Powód: {reason or '-'}",
                         actor_id=human.get("id"), actor_label=human.get("full_name"))
    with db.tx(conn):
        db.update(conn, "proposals", pid, {"status": "rejected", "decided_by": str(human.get("id")),
                                            "decided_at": db.ts(), "log_id": log_id,
                                            "result": db.dumps({"reason": reason})})
    return get(conn, pid)


def pending_plans(conn: sqlite3.Connection) -> list[dict]:
    """Pending proposals grouped by the request that produced them, so one request = one decision."""
    groups: dict[str, dict] = {}
    for p in sorted(listing(conn, status="pending", limit=300), key=lambda x: x["id"]):
        key = p["run_id"] or f"single-{p['id']}"
        if key not in groups:
            run = db.row(conn, "SELECT * FROM ai_runs WHERE run_id = ?", (p["run_id"],)) if p["run_id"] else None
            groups[key] = {"key": key, "run_id": p["run_id"], "has_trace": bool(run),
                           "request": (run or {}).get("request") or p["summary"],
                           "actor": (run or {}).get("actor_label") or "", "ts": (run or {}).get("ts") or p["ts"],
                           "source": (run or {}).get("source") or p["source"], "items": []}
        groups[key]["items"].append(p)
    for g in groups.values():
        # the same "verifier unavailable" note on every step is noise: show it once per plan
        vs = [v for p in g["items"] for v in p["verdict_list"]]
        down = bool(vs) and all(v["verdict"] == "unavailable" for v in vs) and all(p["verdict_list"] for p in g["items"])
        g["verifiers_down"] = sorted({f"{v['verifier']}: {v['reason']}" for v in vs}) if down else []
    return sorted(groups.values(), key=lambda g: g["ts"], reverse=True)


def approve_many(conn: sqlite3.Connection, ids: list[int], human: dict, lang: str = "pl") -> list[dict]:
    """Approve several pending proposals in creation order; each one is guarded again when it runs."""
    out = []
    for pid in sorted(set(int(i) for i in ids)):
        try:
            out.append(approve(conn, pid, human, lang))
        except ServiceError as e:
            out.append({"id": pid, "status": "skipped", "error": str(e)})
    return out


def reject_plan(conn: sqlite3.Connection, run_id: str, human: dict, reason: str = "", lang: str = "pl") -> int:
    n = 0
    for p in listing(conn, status="pending", run_id=run_id, limit=300):
        reject(conn, p["id"], human, reason, lang)
        n += 1
    return n
