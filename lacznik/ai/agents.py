"""Multi-agent orchestration.

    request ─► router (planner model, JSON) ─► 1-2 domain agents (planner model + their tools)
                                                   │ write tool calls become proposals
                                                   ▼
                     guard (code) ─► verifier 1 + verifier 2 (other model families, in parallel)
                                                   │ any rejection → one revision round by the agent
                                                   ▼
                          autonomy policy ─► executed | waiting for a human | rejected | blocked

Domain agents: people (staff, volunteers, skills, trainings, shifts, fatigue),
logistics (stock, reservations, expiry, generators), operations (tasks, sites, occupancy,
PSP refuge points) and reports (summaries citing the log). If no planner model is
reachable the assistant answers from computed facts (rule mode) instead of failing.
"""
from __future__ import annotations

import sqlite3
import uuid
from typing import Any, Callable

from .. import config, db
from ..i18n import LANG_NAMES, local, t
from ..services import ServiceError
from ..services import projects as prj
from . import llm, proposals, rules
from .tools import REGISTRY, ToolContext, compact, run_read, schemas
from .trace import Trace, maybe_step

AGENTS: dict[str, dict[str, Any]] = {
    "people": {"domains": ["people"], "title": "People & shifts agent",
               "persona": "You manage staff and volunteers: skills, certificates, trainings, shifts and fatigue. "
                          "Fix fatigue-limit problems by swapping in eligible, rested people (use shift_candidates). "
                          "Fill missing shift places. When the user needs a number of people for an incident, use "
                          "call_out_volunteers (code picks only eligible, rested people). If nobody is eligible for a "
                          "needed skill, propose a short training. Match languages when a shift or task needs one."},
    "logistics": {"domains": ["logistics"], "title": "Logistics agent",
                  "persona": "You manage warehouses, stock lots (first expiry, first out), reservations, expiry and "
                             "assets such as generators. Keep life-critical supplies (water, food, infant formula, "
                             "fuel) above 24 hours at every open site by proposing reservations from a warehouse "
                             "with available stock; never over-reserve. For physical work (refuelling, delivery) "
                             "create a task: you cannot record that it happened."},
    "operations": {"domains": ["operations"], "title": "Operations agent",
                   "persona": "You run the operation: tasks and their priority, shelter sites, occupancy and the "
                              "official PSP refuge points. When a new incident is reported, create ONE incident task "
                              "(severity 4-5 if lives or vulnerable people are at risk; put unconfirmed numbers in the "
                              "description as unconfirmed) and, if supplies are requested, ONE delivery task whose "
                              "description lists every item with its quantity. Assign urgent tasks to the best eligible person "
                              "(task_candidates). Record occupancy only when the user states a number. Use "
                              "find_shelters for overflow or evacuees; opening a site always needs human approval."},
    "reports": {"domains": ["reports"], "title": "Reporting agent",
                "persona": "You summarise what happened using the project log and computed facts. Cite log entries "
                           "as [#id]. Never add facts that are not in the tools' output."},
}

BASE = """You are the {title} in Łącznik, an offline-capable crisis-coordination system (shelters, staff, volunteers,
supplies) used in Poland. Other agents handle other areas. {persona}

Rules:
1. Facts only from tools. Never invent people, ids, numbers or places. If a tool returns an error, fix the call.
2. Call `situation` first unless the request is trivial.
3. Write tools create PROPOSALS: nothing changes yet. Code checks hard rules and two independent models verify
   each proposal against the database before it runs or a human approves it. Give a short factual `reason`
   naming the facts (ids, numbers) it relies on: humans read it in the decision log.
4. Fatigue limits protect volunteers: never pick a person with violations; prefer rested, qualified people.
5. You have no phone numbers, addresses or health data; never ask for them.
6. Finish with a short answer in {language} (max 8 lines): what you found, with numbers from tools, and what
   you proposed. Do not claim a proposal was executed: the system reports outcomes after verification.
7. Propose as few actions as possible (at most {max_props} per request; a human may have to approve each).
   Combine related needs: one task per incident or job, listing all items and quantities in its description.
   Never create a separate task, notification or proposal per item.

Context: now {now} ({tz}); project #{project_id} "{project}"; user: {user} ({role})."""

ROUTER = """Choose which agents should handle the user's message in a crisis-coordination system.
Agents: people (staff, volunteers, skills, certificates, trainings, shifts, fatigue), logistics (stock, warehouses,
reservations, expiry, generators, fuel), operations (tasks, shelter sites, occupancy, official refuge points,
status updates), reports (summaries of what happened).
A report of a NEW incident or need (fire, collapse, flood, evacuation, missing people, "we need N volunteers")
needs ["operations", "people"]: operations records it as tasks, people calls out and assigns volunteers.
A question that is only about meaning or how the system works needs just one agent.
Also detect the language of the message: pl, en, uk or ru.
Answer with JSON only: {"agents": ["<most relevant>", "<optional second>"], "language": "pl", "reason": "<why, max 15 words>"}"""

INCIDENT_WORDS = ("pożar", "pozar", "ogień", "zawal", "zawał", "gruz", "ewakuac", "powód", "zaginion", "wypadek",
                  "fire", "collapse", "rubble", "ruins", "evacuat", "flood", "missing", "accident", "incident",
                  "пожеж", "пожар", "завал", "евакуац", "эвакуац", "повін", "наводн")

KEYWORDS = {
    "people": ("zmęcz", "dyżur", "grafik", "wolontariusz", "szkolen", "umiejęt", "certyfik", "fatigue", "shift",
               "volunteer", "training", "skill", "втом", "черг", "волонт", "навч", "устал", "дежур", "смен"),
    "logistics": ("wod", "zapas", "magazyn", "rezerw", "paliw", "agregat", "termin", "stock", "water", "fuel",
                  "generator", "warehouse", "вод", "запас", "склад", "пальн", "топлив"),
    "operations": ("zadani", "schron", "miejsc", "obłoż", "task", "shelter", "site", "occupancy", "завдан", "задач",
                   "укрит", "укрыт", "люд"),
    "reports": ("raport", "podsum", "report", "summary", "звіт", "отчёт", "отчет", "підсум", "итог"),
}

Emit = Callable[[dict], None]


def _route_keywords(text: str) -> list[str]:
    low = text.lower()
    if any(w in low for w in INCIDENT_WORDS):
        return ["operations", "people"]
    hits = [name for name, words in KEYWORDS.items() if any(w in low for w in words)]
    return hits[:2] or ["operations"]


def route(text: str) -> tuple[list[str], str | None, dict]:
    """(agents, language or None, info for the decision trace)."""
    try:
        c = llm.chat("planner", [{"role": "system", "content": ROUTER}, {"role": "user", "content": text[:2000]}],
                     json_mode=True, temperature=0.0, max_tokens=600)
        data = llm.extract_json(c.content) or {}
        agents = [a for a in (data.get("agents") or []) if a in AGENTS][:2]
        lang = data.get("language") if data.get("language") in config.LANGS else None
        if agents:
            return agents, lang, {"method": "model", "model": c.model, "reason": str(data.get("reason") or "")[:300]}
        return _route_keywords(text), lang, {"method": "keywords", "model": c.model,
                                             "reason": "model answer had no valid agent list"}
    except llm.AllModelsDown:
        raise
    except llm.LLMError as e:
        return _route_keywords(text), None, {"method": "keywords", "reason": f"router model error: {str(e)[:200]}"}


def _assistant_msg(c: llm.Completion) -> dict:
    msg: dict[str, Any] = {"role": "assistant", "content": c.content or None}
    if c.tool_calls:
        msg["tool_calls"] = [{"id": tc.id, "type": "function", "function": {"name": tc.name, "arguments": tc.raw}}
                             for tc in c.tool_calls]
    return msg


def _agent_loop(ctx: ToolContext, agent: str, messages: list[dict], emit: Emit, max_steps: int) -> str:
    spec = AGENTS[agent]
    tool_list = schemas(spec["domains"], ctx.actor)
    allowed = {s["function"]["name"] for s in tool_list}
    final = ""
    cap = config.MAX_PROPOSALS_PER_RUN * (3 if ctx.source == "autopilot" else 1)
    for _ in range(max_steps):
        c = llm.chat("planner", messages, tools=tool_list, temperature=0.2, max_tokens=4000)
        messages.append(_assistant_msg(c))
        raw = c.raw_message or {}
        hidden = raw.get("reasoning_content") or raw.get("reasoning") or ""
        if c.content or hidden:
            maybe_step(ctx.trace, "thought", {"text": c.content, "hidden_reasoning": hidden if isinstance(hidden, str)
                                              else str(hidden), "calls": [tc.name for tc in c.tool_calls],
                                              "final": not c.tool_calls, "latency_ms": c.latency_ms},
                       agent=agent, model=c.model)
        if not c.tool_calls:
            final = c.content
            break
        for tc in c.tool_calls:
            tl = REGISTRY.get(tc.name)
            if tc.error:
                result: Any = {"error": tc.error}
            elif not tl or tc.name not in allowed:
                result = {"error": f"tool {tc.name} is not available to this agent"}
            elif tl.kind == "write" and (db.scalar(ctx.conn, "SELECT COUNT(*) FROM proposals WHERE run_id = ?",
                                                   (ctx.run_id,)) or 0) >= cap:
                result = {"error": f"limit of {cap} proposals per request reached: put the remaining needs into the "
                                   "proposals already made (one task can list many items) and finish"}
            elif tl.kind == "read":
                try:
                    result = run_read(ctx, tc.name, tc.arguments)
                    ctx.evidence.append({"tool": tc.name, "args": tc.arguments})
                except (ServiceError, ValueError, TypeError, KeyError) as e:
                    result = {"error": str(e)}
                maybe_step(ctx.trace, "read", {"args": tc.arguments, "result": compact(result)},
                           agent=agent, tool=tc.name, model=c.model)
            else:
                p = proposals.create(ctx, tc.name, tc.arguments, tc.arguments.get("reason") or c.content, agent)
                result = {"proposal_id": p["id"], "summary": p["summary"],
                          "status": "blocked by rules" if p["guard_list"] else "draft, will be verified",
                          "violations": p["guard_list"]}
                emit({"type": "proposal", "agent": agent, "proposal": _brief(p)})
            if isinstance(result, dict) and result.get("error") and not (tl and tl.kind == "read"):
                maybe_step(ctx.trace, "error", {"args": tc.arguments, "error": result["error"]},
                           agent=agent, tool=tc.name, model=c.model)
            emit({"type": "tool", "agent": agent, "tool": tc.name, "kind": tl.kind if tl else "?",
                  "args": tc.arguments, "result_preview": compact(result)[:300]})
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": compact(result)})
        final = c.content or final
    return final.strip()


def _brief(p: dict) -> dict:
    return {"id": p["id"], "tool": p["tool"], "summary": p["summary"], "risk": p["risk"], "status": p["status"],
            "guard": p["guard_list"], "verdicts": p["verdict_list"], "source": p["source"]}


def _outcome_lines(ps: list[dict], lang: str) -> list[str]:
    lines = []
    for p in ps:
        vs = p["verdict_list"]
        approve = sum(1 for v in vs if v["verdict"] == "approve")
        answered = sum(1 for v in vs if v["verdict"] in ("approve", "reject", "uncertain"))
        vtext = t("o_verdicts", lang, a=approve, n=answered) if answered else t("o_no_verifiers", lang)
        if p["status"] == "executed":
            lines.append(t("o_executed", lang, id=p["id"], s=p["summary"], v=vtext))
        elif p["status"] == "pending":
            reasons = "; ".join(v["reason"] for v in vs if v["verdict"] in ("reject", "uncertain") and v["reason"])
            lines.append(t("o_pending", lang, id=p["id"], s=p["summary"], v=vtext) + (f" ({reasons})" if reasons else ""))
        elif p["status"] == "blocked":
            lines.append(t("o_blocked", lang, id=p["id"], s=p["summary"], why="; ".join(p["guard_list"])))
        elif p["status"] == "rejected":
            reasons = "; ".join(v["reason"] for v in vs if v["verdict"] == "reject")
            lines.append(t("o_rejected", lang, id=p["id"], s=p["summary"], why=reasons or "-"))
        elif p["status"] == "failed":
            lines.append(t("o_failed", lang, id=p["id"], s=p["summary"]))
    return lines


def history(conn: sqlite3.Connection, session_id: str, limit: int = 6) -> list[dict]:
    rows = db.rows(conn, "SELECT role, content FROM chat_messages WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                   (session_id, limit))
    rows.reverse()
    return [{"role": r["role"], "content": r["content"][:1500]} for r in rows]


def run(conn: sqlite3.Connection, request: str, actor: dict, *, lang: str = "pl", project_id: int | None = None,
        source: str = "chat", agents: list[str] | None = None, session_id: str | None = None,
        on_event: Emit | None = None, max_steps: int | None = None) -> dict:
    """Handle one request end to end. Returns {run_id, answer, proposals, mode, agents}."""
    emit: Emit = on_event or (lambda e: None)
    run_id = uuid.uuid4().hex[:12]
    project_id = project_id or prj.default_project_id(conn)
    tr = Trace(conn, run_id, source=source, actor=actor, project_id=project_id, request=request)
    ctx = ToolContext(conn=conn, actor=actor, lang=lang, project_id=project_id, run_id=run_id, source=source,
                      request_text=request, trace=tr)
    prior = history(conn, session_id) if session_id else []
    if session_id:
        with db.tx(conn):
            db.insert(conn, "chat_messages", {"session_id": session_id, "role": "user", "content": request})

    def finish(answer: str, mode: str, used: list[str], ps: list[dict], language: str | None = None) -> dict:
        tr.finish(answer=answer, mode=mode, agents=used, language=language or lang)
        if session_id:
            with db.tx(conn):
                db.insert(conn, "chat_messages", {"session_id": session_id, "role": "assistant", "content": answer})
        emit({"type": "done", "answer": answer, "mode": mode})
        return {"run_id": run_id, "answer": answer, "proposals": [_brief(p) for p in ps], "mode": mode,
                "agents": used}

    forced_rules = db.get_setting(conn, "ai_mode", "auto") == "rules"
    if forced_rules or not llm.available("planner"):
        tr.step("mode", {"mode": "rules", "reason": "rule mode chosen in settings" if forced_rules
                         else llm.unavailable_reason("planner")})
        emit({"type": "mode", "mode": "rules"})
        return finish(rules.chat_answer(conn, project_id, lang, actor), "rules", [], [])

    try:
        if agents:
            used, detected = [a for a in agents if a in AGENTS] or ["operations"], None
            info = {"method": "fixed", "reason": f"agents chosen by the caller ({source})"}
        else:
            used, detected, info = route(request)
        answer_lang = detected or lang
        tr.step("route", {"agents": used, "language": answer_lang, **info})
        emit({"type": "route", "agents": used, "language": answer_lang})
        project = prj.project(conn, project_id) if project_id else None
        finals: list[tuple[str, str]] = []
        threads: dict[str, list[dict]] = {}
        steps = max_steps or config.MAX_AGENT_STEPS
        for agent in used:
            spec = AGENTS[agent]
            system = BASE.format(title=spec["title"], persona=spec["persona"], language=LANG_NAMES[answer_lang],
                                 now=local(db.utcnow(), "%Y-%m-%d %H:%M"), tz=config.TIMEZONE,
                                 project_id=project_id or "-", project=(project or {}).get("name", "-"),
                                 user=actor.get("full_name"), role=actor.get("role"),
                                 max_props=config.MAX_PROPOSALS_PER_RUN)
            handoff = "".join(f"\n\nNote from the {AGENTS[a]['title']}: {txt}" for a, txt in finals if txt)
            msgs = [{"role": "system", "content": system}, *prior, {"role": "user", "content": request + handoff}]
            emit({"type": "agent", "agent": agent})
            finals.append((agent, _agent_loop(ctx, agent, msgs, emit, steps)))
            threads[agent] = msgs
    except llm.AllModelsDown as e:
        tr.step("mode", {"mode": "rules", "reason": f"all planner models failed: {str(e)[:300]}"})
        emit({"type": "mode", "mode": "rules", "reason": str(e)[:200]})
        ps = proposals.listing(conn, run_id=run_id)
        settled = proposals.settle(ctx, ps) if ps else []
        answer = rules.chat_answer(conn, project_id, lang, actor)
        if settled:
            answer += "\n\n" + "\n".join(_outcome_lines(settled, lang))
        return finish(answer, "rules", [], settled)

    drafts = sorted((p for p in proposals.listing(conn, run_id=run_id) if p["status"] == "draft"),
                    key=lambda p: p["id"])
    if drafts:
        emit({"type": "verify", "count": len(drafts)})
        proposals.verify_all(ctx, drafts)
        for p in drafts:
            emit({"type": "verdicts", "proposal": _brief(p)})
        # one revision round for proposals a verifier rejected
        rejected = [p for p in drafts if any(v["verdict"] == "reject" for v in p["verdict_list"])]
        if rejected and llm.available("planner"):
            by_agent: dict[str, list[dict]] = {}
            for p in rejected:
                by_agent.setdefault(p["source"], []).append(p)
            for agent, ps in by_agent.items():
                if agent not in threads:
                    continue
                feedback = "Independent verifiers rejected these proposals:\n" + "\n".join(
                    f"#{p['id']} {p['summary']}: " + "; ".join(v["reason"] for v in p["verdict_list"]
                                                               if v["verdict"] == "reject") for p in ps
                ) + "\nIf a clearly better alternative exists, propose it now (new proposal). Otherwise explain."
                threads[agent].append({"role": "user", "content": feedback})
                tr.step("revise", {"feedback": feedback, "proposals": [p["id"] for p in ps]}, agent=agent)
                emit({"type": "revise", "agent": agent, "count": len(ps)})
                try:
                    text = _agent_loop(ctx, agent, threads[agent], emit, 3)
                    finals.append((agent, text))
                except llm.AllModelsDown:
                    break
            new = sorted((p for p in proposals.listing(conn, run_id=run_id)
                          if p["status"] == "draft" and p["id"] not in {d["id"] for d in drafts}),
                         key=lambda p: p["id"])
            if new:
                proposals.verify_all(ctx, new)
                drafts += new
    all_ps = sorted(proposals.listing(conn, run_id=run_id), key=lambda p: p["id"])
    settled = proposals.settle(ctx, all_ps) if all_ps else []
    for p in settled:
        emit({"type": "decision", "proposal": _brief(p)})
    text_parts = [txt for _, txt in finals if txt]
    answer = "\n\n".join(dict.fromkeys(text_parts)) or t("o_nothing", answer_lang)
    lines = _outcome_lines(sorted(settled, key=lambda p: p["id"]), answer_lang)
    if lines:
        answer += "\n\n" + t("o_actions", answer_lang) + "\n" + "\n".join(lines)
    return finish(answer, "ai", used, settled, answer_lang)
