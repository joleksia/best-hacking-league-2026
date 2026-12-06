"""The assistant pipeline: the model reads, code decides.

    message ─► UNDERSTAND  language model → structured intent with names (no ids, no choices)
               │            no model? deterministic parser; its plans wait for a human
               ├─► ASK      code collects the facts for the question, the model only phrases them
               ▼
           RESOLVE         names → records (fuzzy, Polish inflection, Cyrillic, aliases); unclear → a question
           DECIDE          empty slots → decision models: constraints → weighted score → Hungarian
           PLAN            steps with dependencies ("the person created in step 1")
           CHECK           code guard (hard rules) → independent verifier model (does the plan match the
                           request?) → autonomy policy (decision table: execute / wait / reject / block)
           ACT             services write to the database and the hash-chained log
           EXPLAIN         every step says why, in the user's language; the decision trace keeps it all

The language model can misread a message; it cannot pick the wrong volunteer, break a fatigue
limit, invent an id or skip the log. If every model is down the same pipeline runs with the parser.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any, Callable

from .. import config, db
from ..i18n import t
from ..services import people as ppl
from ..services import projects as prj
from . import answer as qa
from . import followup, llm, plan, proposals, understand
from .tools import ToolContext
from .trace import Trace

Emit = Callable[[dict], None]
STAGES = ["understand", "resolve", "decide", "check"]


def history(conn: sqlite3.Connection, session_id: str, limit: int = 6) -> list[dict]:
    rows = db.rows(conn, "SELECT role, content FROM chat_messages WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                   (session_id, limit))
    rows.reverse()
    return [{"role": r["role"], "content": r["content"][:1500]} for r in rows]


MEMORY_TURNS = 4


def memory(conn: sqlite3.Connection, session_id: str | None) -> list[dict]:
    """What this chat already said and did, structured: the last turns with what was understood, the steps and
    their outcome, and any question the assistant asked. Given to the understanding step, so "her", "that
    training", "again" or a one-word answer to a question refer to the right things."""
    if not session_id:
        return []
    try:
        return json.loads(db.get_setting(conn, f"session_ctx:{session_id}", "[]") or "[]")[-MEMORY_TURNS:]
    except ValueError:
        return []


def _remember(conn: sqlite3.Connection, session_id: str | None, turn: dict) -> None:
    if not session_id:
        return
    turns = (memory(conn, session_id) + [turn])[-MEMORY_TURNS:]
    with db.tx(conn):
        db.set_setting(conn, f"session_ctx:{session_id}", json.dumps(turns, ensure_ascii=False, default=str))


def brief(p: dict) -> dict:
    return {"id": p["id"], "tool": p["tool"], "summary": p["summary"], "risk": p["risk"], "status": p["status"],
            "guard": p["guard_list"], "verdicts": p["verdict_list"], "source": p["source"],
            "why": (p.get("rationale") or "")[:300], "origin": p.get("origin") or "ai"}


def outcome_lines(ps: list[dict], lang: str, with_why: bool = True) -> list[str]:
    from . import verify
    lines = []
    for p in ps:
        vs = p["verdict_list"]
        c = verify.tally(vs)
        vtext = t("o_verdicts", lang, a=c["approve"], n=c["answered"]) if c["answered"] else t("o_no_verifiers", lang)
        if p["status"] == "executed":
            line = t("o_executed", lang, id=p["id"], s=p["summary"], v=vtext)
        elif p["status"] == "pending":
            reasons = "; ".join(v["reason"] for v in vs if v["verdict"] in ("reject", "uncertain") and v["reason"])
            line = t("o_pending", lang, id=p["id"], s=p["summary"], v=vtext) + (f" ({reasons})" if reasons else "")
        elif p["status"] == "blocked":
            line = t("o_blocked", lang, id=p["id"], s=p["summary"], why="; ".join(p["guard_list"]))
        elif p["status"] == "rejected":
            line = t("o_rejected", lang, id=p["id"], s=p["summary"],
                     why="; ".join(v["reason"] for v in vs if v["verdict"] == "reject") or "-")
        elif p["status"] == "failed":
            line = t("o_failed", lang, id=p["id"], s=p["summary"])
        else:
            continue
        why = (p.get("rationale") or "").strip()
        if with_why and why and p["status"] in ("executed", "pending") and p["source"] in ("assistant", "parser"):
            line += "\n   ↳ " + why[:220]
        lines.append(line)
    return lines


def _follow_up(ctx: ToolContext, executed: list[dict], before: dict[int, set[int]], parts: list[str],
               lang: str) -> list[dict]:
    """After a supervisor's own command ran: ask who fills the gaps it left (followup.py)."""
    if not executed:
        return []
    steps, notes = followup.suggest(ctx.conn, executed, before, lang)
    if ctx.trace:
        ctx.trace.step("decide", {"decisions": [{"model": "follow-up", "steps": steps, "notes": notes}]})
    made: list[dict] = []
    for st in steps:
        args = dict(st["args"])
        if st["after"] is not None:
            args["$after"] = {"$ref": made[st["after"]]["id"], "label": made[st["after"]]["summary"]}
        made.append(proposals.create(ctx, st["tool"], args, st["why"], "assistant", origin="suggestion"))
    out = proposals.settle(ctx, made) if made else []
    if out:
        parts.append(t("o_follow_up", lang) + "\n" + "\n".join(
            f"• #{p['id']} {p['summary']}\n   ↳ {(p.get('rationale') or '')[:260]}" for p in out if p["status"] == "pending"))
    if notes:
        parts.append("\n".join("ℹ " + n for n in notes))
    return out


def decide_from_ui(conn: sqlite3.Connection, pid: int, approve: bool, human: dict, lang: str) -> dict:
    """Approve or reject one proposal from a chat card (no page reload). An approved command that leaves a gap
    gets follow-up suggestions, exactly as in the chat. Returns {proposal, followups, notes}."""
    p = proposals.get(conn, pid)
    if not p:
        raise proposals.ServiceError(t("err_proposal_closed", lang))
    if not approve:
        return {"proposal": brief(proposals.reject(conn, pid, human, t("o_declined_in_chat", "pl"), lang)),
                "followups": [], "notes": []}
    before = followup.snapshot(conn, followup.people_of(p))
    done = proposals.approve(conn, pid, human, lang)
    project_id = db.scalar(conn, "SELECT project_id FROM ai_runs WHERE run_id = ?", (p["run_id"],)) if p["run_id"] else None
    ctx = ToolContext(conn=conn, actor=human, lang=lang, project_id=project_id or prj.default_project_id(conn),
                      run_id=p["run_id"] or "", source="chat")
    parts: list[str] = []
    extra = _follow_up(ctx, [done] if done["status"] == "executed" else [], before, parts, lang)
    return {"proposal": brief(done), "followups": [brief(x) for x in extra],
            "notes": [x for x in parts if x.startswith("ℹ")]}


def _confirm(ctx: ToolContext, mem: list[dict], yes: bool, parts: list[str], lang: str) -> list[dict]:
    """The user's yes/no to what this chat left waiting (suggestions, steps that needed approval)."""
    waiting: list[int] = []
    for m in reversed(mem):
        ids = [i for i in m.get("pending_ids") or []
               if db.scalar(ctx.conn, "SELECT status FROM proposals WHERE id = ?", (i,)) == "pending"]
        if ids:
            waiting = ids
            break
    if not waiting:
        parts.append(t("o_nothing_pending", lang))
        return []
    if yes:
        people = set().union(*[followup.people_of(p) for p in (proposals.get(ctx.conn, i) for i in waiting) if p])
        before = followup.snapshot(ctx.conn, people)
        res = [r for r in proposals.approve_many(ctx.conn, waiting, ctx.actor, lang) if "args_obj" in r]
    else:
        res = [proposals.reject(ctx.conn, i, ctx.actor, t("o_declined_in_chat", "pl"), lang) for i in waiting]
    if ctx.trace:
        ctx.trace.step("decision", {"decision": "approved by the supervisor in the chat" if yes else "declined in the chat",
                                    "rule": "dr_human_command" if yes else "dr_manual", "proposals": waiting})
    lines = outcome_lines(res, lang, with_why=False)
    parts.append((t("o_confirmed", lang) if yes else t("o_declined", lang)) + ("\n" + "\n".join(lines) if lines else ""))
    if yes:
        res += _follow_up(ctx, [p for p in res if p["status"] == "executed"], before, parts, lang)
    return res


def _link(args: dict, ids: dict[int, int]) -> dict:
    """Step references → proposal references ({"$ref": step} → {"$ref": proposal id}), also inside lists."""
    def one(v: Any) -> Any:
        return {**v, "$ref": ids[v["$ref"]]} if isinstance(v, dict) and "$ref" in v else v
    return {k: [one(x) for x in v] if isinstance(v, list) else one(v) for k, v in args.items()}


def run(conn: sqlite3.Connection, request: str, actor: dict, *, lang: str = "pl", project_id: int | None = None,
        source: str = "chat", session_id: str | None = None, on_event: Emit | None = None,
        intent: understand.Intent | None = None, agents: Any = None, max_steps: Any = None) -> dict:
    """Handle one message end to end. Returns {run_id, answer, proposals, mode, agents}.
    `intent` skips the understanding step (MCP clients call actions directly, with names).
    (`agents` and `max_steps` are accepted for old callers and ignored.)"""
    emit: Emit = on_event or (lambda e: None)
    run_id = uuid.uuid4().hex[:12]
    if not project_id and session_id:   # the incident this chat is about (set when an incident is opened or chosen)
        sp = db.get_setting(conn, f"session_project:{session_id}", "")
        if sp.isdigit() and db.scalar(conn, "SELECT id FROM projects WHERE id = ? AND status = 'active'", (int(sp),)):
            project_id = int(sp)
    project_id = project_id or prj.default_project_id(conn)
    tr = Trace(conn, run_id, source=source, actor=actor, project_id=project_id, request=request, session_id=session_id)
    ctx = ToolContext(conn=conn, actor=actor, lang=lang, project_id=project_id, run_id=run_id, source=source,
                      request_text=request, trace=tr)
    prior = history(conn, session_id) if session_id else []
    mem = memory(conn, session_id)
    turn: dict[str, Any] = {"user": request[:600]}
    if session_id:
        with db.tx(conn):
            db.insert(conn, "chat_messages", {"session_id": session_id, "role": "user", "content": request})

    def finish(text: str, mode: str, ps: list[dict], language: str) -> dict:
        tr.finish(answer=text, mode=mode, agents=STAGES, language=language)
        turn["results"] = [f"#{p['id']} {p['status']}: {p['summary']}" for p in ps][:12]
        turn["answer"] = text[:700]
        _remember(conn, session_id, turn)
        if session_id:
            with db.tx(conn):
                db.insert(conn, "chat_messages", {"session_id": session_id, "role": "assistant", "content": text})
        emit({"type": "done", "answer": text, "mode": mode})
        return {"run_id": run_id, "answer": text, "proposals": [brief(p) for p in ps], "mode": mode, "agents": STAGES}

    # ---- 1. understand
    llm.sync_cloud_switch(conn)
    forced_rules = db.get_setting(conn, "ai_mode", "auto") == "rules"
    why_parser = ""
    if intent is not None:
        pass                                 # already structured (MCP / IDE tool call)
    elif forced_rules:
        why_parser = "rule mode chosen in settings"
    elif not llm.available("planner"):
        why_parser = llm.unavailable_reason("planner")
    else:
        try:
            intent = understand.with_model(conn, request, actor, project_id, prior, mem)
        except llm.LLMError as e:          # includes AllModelsDown: cloud and local failed
            why_parser = f"model failed: {str(e)[:300]}"
    if intent is None:
        intent = understand.with_parser(request, actor, lang)
        tr.step("mode", {"mode": "rules", "reason": why_parser})
        emit({"type": "mode", "mode": "rules", "reason": why_parser[:200]})
    out_lang = intent.language or lang
    ctx.lang = out_lang
    mode = "ai" if intent.method == "model" else "rules"
    tr.step("understand", intent.brief(), model=intent.model)
    turn["understood"] = [f"{a['action']}({json.dumps(a['args'], ensure_ascii=False)})" for a in intent.actions][:8]
    if intent.topics:
        turn["asked_about"] = {"topics": intent.topics, "about": intent.about}
    emit({"type": "understand", "kind": intent.kind, "actions": [a["action"] for a in intent.actions],
          "language": out_lang, "method": intent.method})
    parts: list[str] = []
    if intent.kind == "chat" and not intent.actions:
        return finish(intent.reply or t("o_hello", out_lang), mode, [], out_lang)
    if intent.reply and intent.actions:
        parts.append(intent.reply)

    # ---- 2. questions: facts by code, words by the model
    if intent.kind == "ask" or (intent.topics and not intent.actions):
        earlier = "".join(f"\n(earlier) user: {m['user']}\n(earlier) assistant: {m.get('answer', '')[:400]}" for m in mem[-2:])
        text, info = qa.answer(ctx, request + earlier, intent.topics, intent.about, out_lang,
                               use_model=intent.method == "model")
        tr.step("lookup", info, model=info.get("model"))
        emit({"type": "facts", "topics": intent.topics})
        parts.append(text)

    # ---- 3. resolve, decide, plan; 4. check; 5. act
    settled: list[dict] = []
    human = (ppl.is_supervisor(actor) and not actor.get("is_ai") and source in ("chat", "acp", "mcp"))
    confirms = [a for a in intent.actions if a["action"] == "confirm"]
    actions = [a for a in intent.actions if a["action"] != "confirm"]
    if confirms:                          # "tak" / "nie" to what this chat suggested or asked to approve
        settled += _confirm(ctx, mem, confirms[-1]["args"].get("answer") == "yes", parts, out_lang)
    if actions:
        pl = plan.build(ctx, actions)
        tr.step("resolve", {"resolutions": pl.resolutions})
        if pl.decisions:
            tr.step("decide", {"decisions": pl.decisions})
        tr.step("plan", {"steps": [{"tool": s.tool, "args": s.args, "why": s.why, "action": s.action, "origin": s.origin}
                                   for s in pl.steps],
                         "issues": [{"kind": i.kind, "action": i.action, "text": i.text} for i in pl.issues]})
        emit({"type": "plan", "steps": len(pl.steps), "issues": len(pl.issues)})
        src = "assistant" if intent.method == "model" else "parser"
        ids: dict[int, int] = {}
        for i, st in enumerate(pl.steps[: config.MAX_PROPOSALS_PER_RUN]):
            p = proposals.create(ctx, st.tool, _link(st.args, ids), st.why, src,
                                 origin=st.origin if human else "ai")
            ids[i] = p["id"]
            emit({"type": "proposal", "agent": src, "proposal": brief(p)})
        made = sorted(proposals.listing(conn, run_id=run_id), key=lambda p: p["id"])
        before = followup.snapshot(conn, set().union(*[followup.people_of(p) for p in made if p["origin"] == "human"]))
        drafts = [p for p in made if p["status"] == "draft"]
        if drafts:
            emit({"type": "verify", "count": len(drafts)})
            proposals.verify_all(ctx, drafts)
            for p in drafts:
                emit({"type": "verdicts", "proposal": brief(p)})
        done = proposals.settle(ctx, sorted(proposals.listing(conn, run_id=run_id), key=lambda p: p["id"]))
        settled += done
        for p in done:
            emit({"type": "decision", "proposal": brief(p)})
        turn["questions"] = [i.text for i in pl.issues][:6]
        if pl.issues:
            parts.append("\n".join("❓ " + i.text if i.kind in ("ambiguous", "not_found", "missing") else "ℹ " + i.text
                                   for i in pl.issues))
        lines = outcome_lines(done, out_lang)
        if lines:
            parts.append(t("o_actions", out_lang) + "\n" + "\n".join(lines))
        settled += _follow_up(ctx, [p for p in done if p["status"] == "executed" and p["origin"] == "human"], before,
                              parts, out_lang)
        if intent.method == "parser" and any(p["status"] == "pending" for p in done):
            parts.append(t("o_parser_mode", out_lang))
        if not done and not pl.issues:
            parts.append(t("o_nothing_planned", out_lang))
    turn["pending_ids"] = [p["id"] for p in settled if p["status"] == "pending"]
    if intent.dropped and intent.method == "model":
        tr.step("error", {"error": "; ".join(intent.dropped)})
    text = "\n\n".join(p for p in parts if p) or t("o_nothing", out_lang)
    return finish(text, mode, settled, out_lang)
