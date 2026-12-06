"""Proposal lifecycle: draft -> guard -> verifiers -> policy -> executed | pending | rejected | blocked.

Autonomy policy (setting 'autonomy'; the header switch toggles auto <-> manual):
  auto      (default, "autopilot") low- and medium-risk actions run by themselves; high risk waits
  assisted  only low-risk actions run by themselves
  manual    nothing runs without a human

The policy is a decision table (DECISION_TABLE, first matching row wins): the code guard must pass;
a verifier rejection rejects; "uncertain" waits for a human; a plan read by the parser (no model)
waits for a human; then the risk must be allowed by the autonomy level. A verifier approval runs it.
If the verifier is unreachable the guard alone decides, so work does not stall when the cloud is gone
(the decision trace marks these as guard-only).

Plans have dependencies: an argument {"$ref": <proposal id>, "field": "person_id"} is filled with the
result of that earlier proposal when it has run ("grant the skill to the person created in step 1").
A step waits while its dependency waits, and is blocked if the dependency was not carried out.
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

# The autonomy policy as a decision table, in order: (rule code, condition, outcome). Shown in the docs and
# the decision trace; decide_explained() implements exactly these rows.
DECISION_TABLE = [
    ("dr_guard", "the code guard found a violation (applies to humans' commands too)", "blocked"),
    ("dr_misread", "a supervisor's own command, but the verifier says it does not match the message", "pending"),
    ("dr_verifier_reject", "the verifier rejected a step the AI chose", "rejected"),
    ("dr_human_command", "a supervisor's own command: the action and every person/place were named by them", "execute"),
    ("dr_suggestion", "a follow-up the AI suggests after a command (e.g. who fills the freed place)", "pending"),
    ("dr_doubt", "the verifier is uncertain about a step the AI chose", "pending"),
    ("dr_parser_confirm", "the request was read without a model (parser) and the AI chose something", "pending"),
    ("dr_manual", "autonomy = manual", "pending"),
    ("dr_risk_needs_human", "the risk is above what the autonomy level allows", "pending"),
    ("dr_verified", "the verifier approved", "execute"),
    ("dr_guard_only", "verifier unreachable, guard passed", "execute"),
]
# Commands the parser reads reliably enough to run as a supervisor's own command (names must resolve exactly).
PARSER_SAFE = {"swap_shift", "record_attendance", "relieve_person", "unassign_shift", "assign_shift", "assign_task"}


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


def _is_ref(v: Any) -> bool:
    return isinstance(v, dict) and "$ref" in v


def refs(args: dict) -> list[int]:
    """Proposal ids this step depends on: argument references (also inside lists, e.g. person_ids) and the
    ordering-only key "$after"."""
    out = []
    for v in args.values():
        if _is_ref(v):
            out.append(int(v["$ref"]))
        elif isinstance(v, list):
            out += [int(x["$ref"]) for x in v if _is_ref(x)]
    return out


def _result_value(result: Any, field: str) -> Any:
    if isinstance(result, dict):
        return result.get(field) if result.get(field) is not None else result.get("id")
    return result


def substitute(conn: sqlite3.Connection, args: dict) -> tuple[dict | None, str, str]:
    """Fill references from executed dependencies. Returns (args, problem, message):
    problem '' = ready, 'wait' = a dependency still waits, 'failed' = a dependency was not carried out."""
    def fill(v: dict) -> tuple[Any, str, str]:
        dep = db.row(conn, "SELECT id, status, result FROM proposals WHERE id = ?", (int(v["$ref"]),))
        if not dep:
            return None, "failed", str(v["$ref"])
        if dep["status"] in ("pending", "draft"):
            return None, "wait", str(dep["id"])
        if dep["status"] != "executed":
            return None, "failed", str(dep["id"])
        value = _result_value(json.loads(dep["result"] or "null"), v.get("field") or "id")
        return (value, "", "") if value is not None else (None, "failed", str(dep["id"]))

    out = dict(args)
    for k, v in args.items():
        if _is_ref(v):
            value, problem, dep = fill(v)
            if problem:
                return None, problem, dep
            if k.startswith("$after"):        # ordering only: nothing to fill in
                del out[k]
            else:
                out[k] = value
        elif isinstance(v, list) and any(_is_ref(x) for x in v):
            items = []
            for x in v:
                if _is_ref(x):
                    value, problem, dep = fill(x)
                    if problem:
                        return None, problem, dep
                    items.append(value)
                else:
                    items.append(x)
            out[k] = items
    return out, "", ""


def _display(args: dict) -> dict:
    """Arguments for the human-readable summary: a reference shows the name of what it refers to."""
    out = {}
    for k, v in args.items():
        if _is_ref(v):
            out[k] = str(v.get("label") or f"(#{v['$ref']})")
        elif isinstance(v, list):
            out[k] = [str(x.get("label") or f"(#{x['$ref']})") if _is_ref(x) else x for x in v]
        else:
            out[k] = v
    return out


def guard(ctx: ToolContext, tool_name: str, args: dict) -> list[str]:
    tl = REGISTRY.get(tool_name)
    if not tl or tl.kind != "write":
        return [f"unknown action {tool_name}"]
    if tl.min_role == "supervisor" and ctx.actor.get("role") != "supervisor":
        return [t("err_forbidden", ctx.lang)]
    if tl.on_behalf:  # facts and decisions only a supervisor can give: never from the autopilot
        a = ctx.actor
        if ctx.source not in ("chat", "acp", "mcp") or a.get("is_ai") or a.get("role") != "supervisor" or not a.get("id"):
            return [t("err_on_behalf", ctx.lang)]
    missing = [r for r in tl.required if args.get(r) in (None, "", [])]
    if missing:
        return [f"missing arguments: {', '.join(missing)}"]
    if refs(args):
        return []    # depends on an earlier step: checked in full when that step has run (execute guards again)
    try:
        return list(tl.guard(ctx, args)) if tl.guard else []
    except (ServiceError, ValueError, TypeError, KeyError) as e:
        return [str(e) or e.__class__.__name__]


def recent_duplicate(conn: sqlite3.Connection, key: str, hours: float = 6) -> dict | None:
    return db.row(conn, """SELECT * FROM proposals WHERE dedupe_key = ? AND status IN ('pending','executed','draft')
                           AND ts > ? ORDER BY id DESC LIMIT 1""",
                  (key, db.ts(db.utcnow() - timedelta(hours=hours))))


def create(ctx: ToolContext, tool_name: str, args: dict, rationale: str, source: str, origin: str = "ai") -> dict:
    tl = REGISTRY.get(tool_name)
    risk = tl.risk if tl else "high"
    summary = _safe(tl.describe, ctx, _display(args)) if tl and tl.describe else tool_name
    if refs(args) and str(summary).startswith("("):
        summary = tool_name + ": " + ", ".join(str(x) for k, x in _display(args).items()
                                               if isinstance(x, str) and x and k != "reason")[:300]
    violations = guard(ctx, tool_name, args)
    with db.tx(ctx.conn):
        pid = db.insert(ctx.conn, "proposals", {
            "run_id": ctx.run_id, "source": source, "actor_id": ctx.actor.get("id"), "tool": tool_name,
            "args": db.dumps(args), "summary": str(summary)[:400], "rationale": (rationale or "")[:2000],
            "risk": risk, "dedupe_key": _dedupe_key(tool_name, args), "guard": db.dumps(violations),
            "status": "blocked" if violations else "draft", "origin": origin,
        })
    maybe_step(ctx.trace, "proposal", {"args": args, "reason": rationale or "", "summary": str(summary)[:400],
                                       "risk": risk, "guard": violations, "origin": origin,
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
    """Attach fresh DB facts and run the verifier on all draft proposals of a run."""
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
    """('execute' | 'pending' | 'rejected' | 'blocked', rule code) for a guarded, verified proposal: the first
    matching row of DECISION_TABLE. The rule code (dr_*) is shown in the decision trace."""
    if p["guard_list"]:
        return "blocked", "dr_guard"
    mode = autonomy(conn)
    c = verify.tally(p["verdict_list"])
    origin = p.get("origin") or "ai"
    if origin == "human":
        # the supervisor decided; the verifier only checks that the message was read right
        if c["reject"]:
            return "pending", "dr_misread"
        if p["source"] == "parser" and p["tool"] not in PARSER_SAFE:
            return "pending", "dr_parser_confirm"
        return "execute", "dr_human_command"
    if c["reject"]:
        return "rejected", "dr_verifier_reject"
    if origin == "suggestion":
        return "pending", "dr_suggestion"
    if c["uncertain"]:
        return "pending", "dr_doubt"
    if p["source"] == "parser":
        return "pending", "dr_parser_confirm"
    if mode == "manual":
        return "pending", "dr_manual"
    if p["risk"] not in RISK_ALLOWED[mode]:
        return "pending", "dr_risk_needs_human"
    if c["approve"]:
        return "execute", "dr_verified"
    # verifier unreachable: the code guard (already passed) decides, so the operation does not stall
    return "execute", "dr_rules_offline" if p["source"] == "rules" else "dr_guard_only"


def decide(conn: sqlite3.Connection, p: dict) -> str:
    return decide_explained(conn, p)[0]


def _exec_actor(p: dict, human: dict | None, conn: sqlite3.Connection | None = None) -> dict:
    tl = REGISTRY.get(p["tool"])
    if not human and tl and tl.on_behalf and conn is not None and p.get("actor_id"):
        # runs in the name of the supervisor who asked for it in the chat or the IDE
        req = db.row(conn, "SELECT * FROM people WHERE id = ? AND active = 1 AND role = 'supervisor'", (p["actor_id"],))
        if req:
            return {**req, "is_ai": False, "full_name": f"{req['full_name']} (przez asystenta AI, propozycja #{p['id']})",
                    "by": f"{req['id']}:assistant:{p['id']}"}
    if human:
        return {**human, "is_ai": False, "full_name": f"{human['full_name']} (zatw. propozycji #{p['id']})",
                "by": f"{human['id']}:proposal:{p['id']}"}
    prefix = "Reguły" if p["source"] in ("rules", "parser") else "Łącznik AI"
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
    actor = _exec_actor(p, human, ctx.conn)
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
        if refs(p["args_obj"]):
            new, problem, dep = substitute(ctx.conn, p["args_obj"])
            if problem:
                status = "pending" if problem == "wait" else "blocked"
                why = t("err_step_waits" if problem == "wait" else "err_step_failed", ctx.lang, id=dep)
                maybe_step(ctx.trace, "decision", {"decision": status, "rule": "dr_waits_for_step" if problem == "wait"
                                                   else "dr_step_failed", "guard": [why]},
                           agent=p["source"], tool=p["tool"], proposal_id=p["id"])
                log_id = logbook.add(ctx.conn, "ai", f"Propozycja #{p['id']} [{p['source']}] {p['summary']} → {why}",
                                     project_id=ctx.project_id, data={"proposal": p["id"]})
                with db.tx(ctx.conn):
                    db.update(ctx.conn, "proposals", p["id"], {"status": status, "log_id": log_id,
                                                                "guard": db.dumps([why] if status == "blocked" else [])})
                out.append(get(ctx.conn, p["id"]))
                continue
            p = _apply_args(ctx, p, new)
            if p["status"] == "blocked":
                out.append(p)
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


def _apply_args(ctx: ToolContext, p: dict, new: dict) -> dict:
    """Store the filled-in arguments of a step whose dependencies ran, and guard it in full."""
    violations = guard(ctx, p["tool"], new)
    tl = REGISTRY.get(p["tool"])
    summary = _safe(tl.describe, ctx, new) if tl and tl.describe else p["summary"]
    with db.tx(ctx.conn):
        db.update(ctx.conn, "proposals", p["id"], {"args": db.dumps(new), "summary": str(summary)[:400],
                                                    "guard": db.dumps(violations),
                                                    **({"status": "blocked"} if violations else {})})
    maybe_step(ctx.trace, "proposal", {"args": new, "summary": str(summary)[:400], "guard": violations,
                                       "reason": "arguments filled from the steps it depends on",
                                       "risk": p["risk"], "status": "blocked" if violations else p["status"]},
               agent=p["source"], tool=p["tool"], proposal_id=p["id"])
    return get(ctx.conn, p["id"])


def approve(conn: sqlite3.Connection, pid: int, human: dict, lang: str = "pl") -> dict:
    p = get(conn, pid)
    if not p or p["status"] != "pending":
        raise ServiceError(t("err_proposal_closed", lang))
    if human.get("role") != "supervisor" or human.get("is_ai"):
        raise ServiceError(t("err_forbidden", lang))
    if refs(p["args_obj"]):
        new, problem, dep = substitute(conn, p["args_obj"])
        if problem:
            raise ServiceError(t("err_step_waits" if problem == "wait" else "err_step_failed", lang, id=dep))
        with db.tx(conn):
            db.update(conn, "proposals", pid, {"args": db.dumps(new)})
        p = get(conn, pid)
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
    if human.get("role") != "supervisor":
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
