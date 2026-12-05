"""Independent verification of proposals by two models from different families.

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

VERIFIER_ROLES = ("verifier_1", "verifier_2")

SYSTEM = """You are an independent safety verifier in an offline crisis-coordination system used in Poland.
Another AI agent proposed the actions below. You check each one against FACTS taken directly from the database.
You do not see other verifiers. Be strict but fair.

APPROVE only if: every claim in the rationale is supported by FACTS; the people, tasks, shifts, items and sites
exist in FACTS; the action respects the LIMITS; nobody vulnerable is put at risk; it is a sensible response to
the request or alert.
REJECT if any fact is contradicted or invented, a limit is broken, a better-qualified or less tired eligible
person is clearly available without reason, the quantity is unjustified, or the action could cause harm.
Use UNCERTAIN when the facts are not enough to decide.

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
    """Run both verifiers in parallel. Returns {proposal_id: [verdict, verdict]}."""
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
