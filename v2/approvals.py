"""Approvals: actions waiting for a supervisor, and the autonomy switch that decides what waits (TREE rule 4).

    mode       supervisor command   autopilot / system action
    autopilot  runs                 runs (logged, supervisors notified through alerts)
    assisted   runs                 low and medium risk run; high risk waits
    manual     runs                 everything waits
"""
from __future__ import annotations

import json
import sqlite3

from . import clock, recipes
from .tools.base import REGISTRY, ToolError, log, must, require_supervisor, row, rows


def autonomy(conn: sqlite3.Connection) -> str:
    r = conn.execute("SELECT value FROM settings WHERE key = 'autonomy'").fetchone()
    return r["value"] if r else "autopilot"


def may_run_alone(conn: sqlite3.Connection, risk: str) -> bool:
    mode = autonomy(conn)
    return mode == "autopilot" or (mode == "assisted" and risk != "high")


def propose(conn: sqlite3.Connection, recipe: str, args: dict, summary: str, *, risk: str | None = None,
            incident_id: int | None = None, kind: str = "action", task_id: int | None = None) -> dict:
    """Queue an action for a supervisor. The same pending summary, or the same action, is never queued twice."""
    if row(conn, "SELECT id FROM approvals WHERE status = 'pending' AND (summary = ? OR (recipe = ? AND args = ? "
                 "AND recipe != ''))", (summary, recipe, json.dumps(args))):
        return {"approval_id": None, "repeated": True}
    risk = risk or (REGISTRY[recipe].risk if recipe in REGISTRY else "low")
    aid = conn.execute("INSERT INTO approvals(kind, incident_id, recipe, args, summary, risk, task_id, created_at) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (kind, incident_id, recipe, json.dumps(args), summary, risk, task_id,
                        clock.iso(clock.now()))).lastrowid
    return {"approval_id": aid, "repeated": False}


def act_or_propose(conn: sqlite3.Connection, recipe: str, args: dict, summary: str, *,
                   incident_id: int | None = None, risk: str | None = None) -> dict:
    """What the autopilot calls: run the recipe as the system if the mode allows, else queue it.
    Recipes open their own transaction, so this is called outside one."""
    risk = risk or REGISTRY[recipe].risk
    if may_run_alone(conn, risk):
        try:
            out = REGISTRY[recipe].fn(conn, None, **args)
            return {"ran": True, **out}
        except ToolError as e:
            return {"ran": False, "error": str(e)}
    conn.execute("BEGIN IMMEDIATE")
    try:
        q = propose(conn, recipe, args, summary, risk=risk, incident_id=incident_id)
    finally:
        conn.execute("COMMIT")
    return {"ran": False, "queued": q}


def decide(conn: sqlite3.Connection, actor: dict, approval_id: int, approve: bool,
           answer: dict | None = None) -> dict:
    """A supervisor approves or rejects. Approving runs the recipe as that supervisor, with force (approving a big
    change IS the force). Task check cards take an answer: {'finished': True} or {'extend_h': 3}."""
    require_supervisor(actor)
    a = must(conn, "approvals", approval_id, "Approval")
    if a["status"] != "pending":
        raise ToolError("This item was already decided.")
    if approve and a["kind"] == "task_check" and not (answer or {}).get("finished") \
            and float((answer or {}).get("extend_h") or 0) <= 0:
        raise ToolError("Answer with finished, or the hours to extend.")     # the card stays open
    # claim it first, so two supervisors clicking at once cannot run it twice
    n = conn.execute("UPDATE approvals SET status = 'approved', decided_by = ?, decided_at = ? "
                     "WHERE id = ? AND status = 'pending'", (actor["id"], clock.iso(clock.now()), approval_id)).rowcount
    if not n:
        raise ToolError("This item was already decided.")
    if not approve:
        conn.execute("UPDATE approvals SET status = 'rejected' WHERE id = ?", (approval_id,))
        conn.execute("BEGIN IMMEDIATE")
        log(conn, actor, "approval", f"Rejected: {a['summary']}", incident_id=a["incident_id"])
        conn.execute("COMMIT")
        return {"status": "rejected"}
    try:
        if a["kind"] == "task_check":
            out = _answer_check(conn, actor, a, answer or {})
        elif a["kind"] == "plan":                                   # approving a plan is the force for its steps
            from .ai import planner
            res = planner.execute_plan(conn, actor, json.loads(a["args"] or "{}").get("steps", []), force=True)
            out = {"done": res["lines"]}
            if not res["ok"]:
                conn.execute("UPDATE approvals SET status = 'failed', result = ? WHERE id = ?",
                             (json.dumps(res, default=str), approval_id))
                return {"status": "failed", "error": res["lines"][-1], **out}
        elif a["kind"] == "completion" or not a["recipe"]:      # completion list, stock request: acknowledged
            out = {"done": ["noted"]}
        else:
            args = json.loads(a["args"] or "{}")
            fn = REGISTRY[a["recipe"]].fn
            if "force" in fn.__code__.co_varnames:
                args["force"] = True
            out = fn(conn, actor, **args)
    except ToolError as e:
        conn.execute("UPDATE approvals SET status = 'failed', result = ? WHERE id = ?",
                     (json.dumps({"error": str(e)}), approval_id))
        return {"status": "failed", "error": str(e)}
    conn.execute("UPDATE approvals SET result = ? WHERE id = ?", (json.dumps(out, default=str), approval_id))
    return {"status": "approved", **out}


def _answer_check(conn: sqlite3.Connection, actor: dict, a: dict, answer: dict) -> dict:
    from .tools import tasks
    if answer.get("finished"):
        return recipes.complete_task(conn, actor, a["task_id"])
    hours = float(answer["extend_h"])
    conn.execute("BEGIN IMMEDIATE")
    try:
        out = tasks.task_extend(conn, actor, a["task_id"], hours)
        conn.execute("UPDATE tasks SET next_action_at = NULL WHERE id = ?", (a["task_id"],))
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
    return {"done": [f"extended to {out['expected_end']}"]}


def pending(conn: sqlite3.Connection, incident_id: int | None = None) -> list[dict]:
    sql = "SELECT * FROM approvals WHERE status = 'pending'"
    if incident_id:
        return rows(conn, sql + " AND (incident_id = ? OR incident_id IS NULL) ORDER BY id", (incident_id,))
    return rows(conn, sql + " ORDER BY id")
