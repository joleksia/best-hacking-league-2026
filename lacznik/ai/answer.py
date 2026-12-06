"""Questions: code collects the facts, the model only puts them into words.

The intent names topics ("fatigue", "stock", "person") and what the question is about ("Anna",
"shift #12"). Code resolves those names, runs the matching read tools and hands the facts to the
model with one instruction: answer from these facts only. No tool calling, no ids to invent, the
same facts every time; a small local model can do it. Without a model the computed situation
summary (rule mode) is the answer.
"""
from __future__ import annotations

import json
from typing import Any

from ..i18n import LANG_NAMES
from ..services import ServiceError
from . import llm, resolve, rules
from .tools import ToolContext, compact, run_read

TOPIC_TOOLS: dict[str, list[tuple[str, dict]]] = {
    "situation": [("situation", {})], "fatigue": [("fatigue_board", {})], "shifts": [("list_shifts", {})],
    "people": [("list_people", {})], "person": [], "tasks": [("list_tasks", {})], "sites": [("list_sites", {})],
    "shelters": [], "stock": [("stock_status", {})], "forecast": [("forecast", {})],
    "expiry": [("expiring_stock", {"days": 7})], "assets": [("assets_status", {})],
    "reservations": [("reservations_list", {})], "trainings": [("list_trainings", {})],
    "certificates": [("pending_certificates", {})], "log": [("project_log", {"since_hours": 24})],
    "incidents": [("list_projects", {})], "catalog": [("catalog", {})],
}

SYSTEM = """You answer a question from a crisis coordinator using ONLY the FACTS below (computed by the system from
its database just now). Answer in {language}, short (max 8 lines), simple words, most important first. Use the
numbers and names exactly as in FACTS. If FACTS do not contain the answer, say so in one sentence and suggest what
to ask instead. Never invent people, numbers or places. Do not show phone numbers, addresses or health data."""


def facts_for(ctx: ToolContext, topics: list[str], about: dict) -> dict[str, Any]:
    calls: list[tuple[str, dict]] = []
    for tp in topics or ["situation"]:
        calls += TOPIC_TOOLS.get(tp, [])
    for etype, mention in (about or {}).items():
        etype = "project" if etype == "incident" else etype
        m = resolve.match(ctx.conn, etype, mention, project_id=ctx.project_id, actor=ctx.actor)
        if m.status != "ok" or isinstance(m.value, dict):
            continue
        if etype == "person":
            calls.append(("person_profile", {"person_id": m.value}))
        elif etype == "shift":
            calls += [("list_shifts", {"hours_ahead": 48}), ("shift_candidates", {"shift_id": m.value})]
        elif etype == "task":
            calls.append(("task_candidates", {"task_id": m.value}))
        elif etype == "site":
            calls += [("forecast", {"site_id": m.value}), ("find_shelters", {"near_site_id": m.value})]
        elif etype == "item":
            calls.append(("stock_status", {}))
    if not calls:
        calls = [("situation", {})]
    out: dict[str, Any] = {}
    for name, args in dict.fromkeys((n, json.dumps(a, sort_keys=True)) for n, a in calls):
        a = json.loads(args)
        try:
            out[name + (f"({args})" if a else "")] = run_read(ctx, name, a)
            ctx.evidence.append({"tool": name, "args": a})
        except (ServiceError, ValueError, TypeError, KeyError) as e:
            out[name] = {"error": str(e)}
    return out


def answer(ctx: ToolContext, question: str, topics: list[str], about: dict, lang: str,
           use_model: bool = True) -> tuple[str, dict]:
    """(answer text, info for the trace)."""
    facts = facts_for(ctx, topics, about)
    info: dict[str, Any] = {"topics": topics, "about": about, "facts": {k: compact(v)[:1500] for k, v in facts.items()}}
    if use_model and llm.available("planner"):
        try:
            c = llm.chat("planner", [{"role": "system", "content": SYSTEM.format(language=LANG_NAMES.get(lang, lang))},
                                     {"role": "user", "content": "QUESTION: " + question[:2000] + "\n\nFACTS:\n" +
                                      compact(facts)[:14000]}], temperature=0.1, max_tokens=1200)
            if c.content.strip():
                info["model"] = c.model
                return c.content.strip(), info
        except llm.LLMError as e:
            info["model_error"] = str(e)[:300]
    info["model"] = None
    return rules.chat_answer(ctx.conn, ctx.project_id, lang, ctx.actor), info
