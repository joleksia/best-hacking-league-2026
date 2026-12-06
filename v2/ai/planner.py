"""Big goals (TREE 9): the main model splits the goal into recipe calls, code dry-runs them on a copy of the
database, the verifier judges each step against the goal, and the main model revises. At most PLAN_ROUNDS
verifier rounds (Q16). The verifier is the other model family when configured, else the same local model (Q17).

Where the plan goes (rule 4): clean plan + autopilot mode -> runs now as the supervisor who asked; otherwise it
waits in Approvals with the verifier's objections. Approving it runs every step in order with force (approval is the
force), stopping at the first step that fails. Steps keep names, not ids, so a step can use what an earlier step
created.
"""
from __future__ import annotations

import json
import sqlite3

from .. import approvals, db
from ..recipes import BigChange
from ..tools import REGISTRY, ToolError
from ..tools.base import log
from . import llm, router

PLAN_ROUNDS = 2
MAX_STEPS = 12


def _clean(steps) -> list[dict]:
    out = []
    for s in (steps or [])[:MAX_STEPS]:
        if isinstance(s, dict) and isinstance(s.get("recipe"), str):
            args = {k: v for k, v in (s.get("args") or {}).items() if k != "force"} \
                if isinstance(s.get("args"), dict) else {}          # a plan never forces; approving it does
            out.append({"recipe": s["recipe"], "args": args,
                        "why": str(s.get("why") or "")[:200]})
    return out


def dry_run(conn: sqlite3.Connection, actor: dict, steps: list[dict]) -> list[dict]:
    """Run the steps on an in-memory copy of the database; report what each did. The real data is untouched."""
    copy = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    copy.row_factory = sqlite3.Row
    conn.backup(copy)
    copy.execute("PRAGMA foreign_keys = ON")
    results = []
    try:
        for s in steps:
            r = _try(copy, actor, s["recipe"], s["args"], force=False)
            if r.get("big"):                     # a big change: note it, then let it happen so later steps can follow
                big = r["error"]
                r = _try(copy, actor, s["recipe"], s["args"], force=True)
                r["big"] = big
                if r["ok"]:
                    r["warnings"] = [f"big change, needs force: {big}"] + r["warnings"]
            results.append(r)
    finally:
        copy.close()
    return results


def _try(conn: sqlite3.Connection, actor: dict, recipe: str, args: dict, force: bool) -> dict:
    if recipe not in REGISTRY or REGISTRY[recipe].kind == "read":
        return {"ok": False, "error": f"no tool called {recipe}"}
    try:
        resolved = router.resolve(conn, recipe, args)
        if force and "force" in REGISTRY[recipe].fn.__code__.co_varnames:
            resolved["force"] = True
        out = router.execute(conn, actor, recipe, resolved)
    except router.Unclear as e:
        return {"ok": False, "error": str(e)}
    except BigChange as e:                 # only reached without force
        return {"ok": False, "error": str(e), "big": True}
    except ToolError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "done": out.get("done", []), "warnings": out.get("warnings", [])}


def _plan_text(steps: list[dict], results: list[dict]) -> str:
    lines = []
    for i, (s, r) in enumerate(zip(steps, results), 1):
        outcome = ("OK: " + "; ".join(r["done"] + [f"warning: {w}" for w in r["warnings"]])) if r["ok"] \
            else f"FAILED: {r['error']}"
        lines.append(f"{i}. {s['recipe']}({json.dumps(s['args'], ensure_ascii=False)}) because {s['why']} -> {outcome}")
    return "\n".join(lines)


def _verify(goal: str, state: str, steps: list[dict], results: list[dict]) -> dict | None:
    if not llm.available("verifier"):
        return None
    try:
        r = router._json("verifier", router.prompt("verifier", goal=goal, state=state, plan=_plan_text(steps, results)),
                         "Check the plan.")
    except llm.LLMError:
        return None
    verdicts = [v for v in r.get("verdicts") or [] if isinstance(v, dict)]
    objections = [f"step {v.get('step')}: {v.get('verdict')} - {v.get('reason') or ''}".strip(" -")
                  for v in verdicts if v.get("verdict") in ("change", "remove")]
    objections += [f"missing: {m}" for m in (r.get("missing") or []) if isinstance(m, str) and m.strip()]
    return {"objections": objections, "model": r.get("_model")}


def plan(conn: sqlite3.Connection, actor: dict, text: str, goal: str, lang: str) -> dict:
    """Plan, dry-run, verify, revise; then run or queue. Returns {kind, lines, approval_id?, steps, objections}."""
    state = router.state(conn, actor)
    revision = ""
    steps: list[dict] = []
    results: list[dict] = []
    objections: list[str] = []
    verified_by = None
    note = ""
    for round_ in range(PLAN_ROUNDS + 1):
        try:
            p = router._json("main", router.prompt("planner", goal=goal, state=state, recipes=router.catalog("recipe"),
                                                   atomic=router.catalog("atomic"), revision=revision), goal)
        except llm.LLMError as e:
            return {"kind": "no_model", "lines": [router._t(lang, "no_model")], "reason": str(e)[:200]}
        steps, note = _clean(p.get("steps")), str(p.get("note") or "")
        if not steps:
            return {"kind": "plan_empty", "lines": [note or "The goal cannot be reached with the available actions."]}
        results = dry_run(conn, actor, steps)
        failed = [f"step {i}: failed in the dry run - {r['error']}" for i, r in enumerate(results, 1) if not r["ok"]]
        if round_ == PLAN_ROUNDS:              # Q16: at most 2 verifier rounds, then the supervisor decides
            objections = failed + objections if failed else objections
            break
        v = _verify(goal, state, steps, results)
        verified_by = v["model"] if v else None
        objections = failed + (v["objections"] if v else [])
        if not objections:
            break
        revision = ("\nYour previous plan:\n" + _plan_text(steps, results) + "\nObjections to fix:\n- "
                    + "\n- ".join(objections) + "\nWrite the corrected plan.\n")
    big = [f"step {i} is a big change: {r['big']}" for i, r in enumerate(results, 1) if r.get("big")]
    clean = not objections and not big and verified_by is not None
    summary = f"Plan: {goal[:160]} ({len(steps)} steps)"
    args = {"goal": goal, "text": text, "steps": steps, "objections": objections, "verified_by": verified_by,
            "note": note}
    with db.tx(conn):
        log(conn, actor, "plan", f"{summary}; verified by {verified_by or 'nobody'}; "
            f"{len(objections)} objection(s)", data={"steps": steps, "objections": objections})
    step_lines = [f"{i}. {s['recipe'].replace('_', ' ')}: {s['why']}" for i, s in enumerate(steps, 1)]
    if clean and approvals.autonomy(conn) == "autopilot":
        out = execute_plan(conn, actor, steps)
        return {"kind": "plan_done", "steps": steps, "objections": [], "lines": step_lines + out["lines"]}
    with db.tx(conn):
        q = approvals.propose(conn, "plan", args, summary, kind="plan", risk="high" if objections else "medium")
    why = ("Not verified: no verifier model answered." if verified_by is None else
           "The verifier still objects:" if objections else "Waiting for approval (mode: " + approvals.autonomy(conn) + ").")
    return {"kind": "plan_queued", "approval_id": q["approval_id"], "steps": steps, "objections": objections,
            "lines": step_lines + [why] + [f"⚠ {o}" for o in objections + big]}


def execute_plan(conn: sqlite3.Connection, actor: dict, steps: list[dict], force: bool = False) -> dict:
    """Run the steps for real, in order; stop at the first failure (earlier steps stay done and logged)."""
    lines: list[str] = []
    for i, s in enumerate(steps, 1):
        r = _try(conn, actor, s["recipe"], s["args"], force=force)
        if not r["ok"]:
            msg = f"Step {i} ({s['recipe']}) stopped the plan: {r['error']}"
            lines.append(f"⚠ {msg}")
            with db.tx(conn):
                log(conn, actor, "plan", msg)
            return {"ok": False, "lines": lines, "done_steps": i - 1}
        lines += r["done"] + [f"⚠ {w}" for w in r["warnings"]]
    return {"ok": True, "lines": lines, "done_steps": len(steps)}
