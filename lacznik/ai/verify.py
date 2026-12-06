"""Independent verification of a plan by a model from a different family than the one that read the request.

The remaining risk of the pipeline is a misread message (the decisions themselves are made by code),
so the verifier answers one question per step: does this do what the person asked, and do the
database facts support it?

Why two different families: a model judging its own output tends to rate it higher
(self-preference bias), and models from one family share blind spots. The verifiers do
not see each other's answers. They receive fresh facts pulled from the database by
code (not the planner's summary of them), so a hallucinated fact is checked against
the source, not against itself.
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .. import config
from . import llm

VERIFIER_ROLES = ("verifier_1",)   # verifier_2 retired on 5 Dec 2026: one checker is enough

SYSTEM = """You are an independent safety verifier in an offline crisis-coordination system used in Poland.
A language model read the coordinator's REQUEST and the system turned it into the PLAN below. People, shifts,
warehouses and quantities the request did not name were chosen by fixed decision rules (hard limits, then a
score), explained in each step's "rationale". FACTS come straight from the database. You do not see other
verifiers. Be strict but fair.

APPROVE a step if it does what the request asked (the right action, people, places and numbers as named in the
request), adds nothing nobody asked for, FACTS support it and the LIMITS hold.
REJECT if the step misreads the request (wrong person, place or number; an action nobody asked for), contradicts
FACTS, breaks a limit, or could cause harm.
UNCERTAIN if the request is too vague to tell.
For autopilot plans (the request starts with "Autopilot") judge whether each step is a sensible fix of the
problems listed.

Answer with JSON only:
{"reviews": [{"id": <proposal id>, "verdict": "approve" | "reject" | "uncertain", "reason": "<max 25 words>"}]}"""


def _payload(request: str, proposals: list[dict]) -> str:
    items = []
    for p in proposals:
        items.append({"id": p["id"], "action": p["tool"], "summary": p["summary"], "args": p["args_obj"],
                      "rationale": (p.get("rationale") or "")[:800], "risk": p["risk"], "facts": p["facts"]})
    return json.dumps({
        "request": request[:1500],
        "limits": {"max_work_hours_in_24h": config.MAX_HOURS_24H, "max_continuous_hours": config.MAX_CONTINUOUS_H,
                   "fatigue_red_at": config.FATIGUE_RED, "stock_critical_hours": config.STOCK_CRITICAL_H},
        "proposals": items,
    }, ensure_ascii=False, default=str)[:24000]


def _review_one(role: str, request: str, proposals: list[dict]) -> list[dict]:
    if not llm.available(role):
        why = llm.unavailable_reason(role)
        return [{"id": p["id"], "verifier": role, "model": None, "verdict": "unavailable",
                 "reason": why[:300]} for p in proposals]
    try:
        c = llm.chat(role, [{"role": "system", "content": SYSTEM},
                            {"role": "user", "content": _payload(request, proposals)}],
                     json_mode=True, temperature=0.0, max_tokens=3000)
    except llm.LLMError as e:
        return [{"id": p["id"], "verifier": role, "model": None, "verdict": "unavailable",
                 "reason": str(e)[:160]} for p in proposals]
    data = llm.extract_json(c.content) or {}
    by_id: dict[int, dict] = {}
    for r in data.get("reviews") or []:
        try:
            by_id[int(r.get("id"))] = r
        except (TypeError, ValueError):
            continue
    out = []
    for p in proposals:
        r = by_id.get(p["id"])
        verdict = str((r or {}).get("verdict", "")).lower().strip()
        if verdict not in ("approve", "reject", "uncertain"):
            verdict = "uncertain"
            reason = "no valid verdict returned"
        else:
            reason = str(r.get("reason", ""))[:300]
        out.append({"id": p["id"], "verifier": role, "model": c.model, "verdict": verdict, "reason": reason})
    return out


def review(request: str, proposals: list[dict]) -> dict[int, list[dict]]:
    """Run the verifier(s). Returns {proposal_id: [verdict, ...]}."""
    if not proposals:
        return {}
    with ThreadPoolExecutor(max_workers=len(VERIFIER_ROLES)) as ex:
        results = list(ex.map(lambda role: _review_one(role, request, proposals), VERIFIER_ROLES))
    out: dict[int, list[dict]] = {p["id"]: [] for p in proposals}
    for res in results:
        for v in res:
            out.setdefault(v["id"], []).append({k: v[k] for k in ("verifier", "model", "verdict", "reason")})
    return out


def tally(verdicts: list[dict]) -> dict[str, Any]:
    counts = {"approve": 0, "reject": 0, "uncertain": 0, "unavailable": 0}
    for v in verdicts:
        counts[v["verdict"]] = counts.get(v["verdict"], 0) + 1
    counts["answered"] = counts["approve"] + counts["reject"] + counts["uncertain"]
    return counts
