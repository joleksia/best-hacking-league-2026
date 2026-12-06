"""Decision trace: why did the AI propose this?

Every assistant, ACP or autopilot request gets one `ai_runs` row and an ordered list of
`ai_steps`:

    route     which agents were chosen, by the model or by keywords, and why
    thought   text the agent wrote between tool calls (its visible plan), plus the
              provider's reasoning text when thinking is switched on and returned
    read      a read tool call: arguments and the facts it returned
    proposal  a write the agent wanted: arguments, its stated reason, guard result
    verify    the database facts given to the verifiers and each verifier's verdict
    revise    feedback sent back to an agent after a rejection
    decision  which policy rule decided the outcome (execute / wait / reject / block)
    answer    the final answer shown to the user
    mode      switch to rule mode (no model reachable) and why

When a run has proposals, the SHA-256 of its steps is written into the hash-chained
log, so the trace can later be checked for changes (`check`).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from .. import config, db, logbook
from ..i18n import t

TEXT_LIMIT = 4000


def _clip(value: Any) -> Any:
    """Keep stored steps readable: long strings are cut, nested data is kept."""
    if isinstance(value, str):
        return value if len(value) <= TEXT_LIMIT else value[:TEXT_LIMIT] + " …"
    if isinstance(value, dict):
        return {k: _clip(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clip(v) for v in value[:60]]
    return value


class Trace:
    def __init__(self, conn: sqlite3.Connection, run_id: str, *, source: str, actor: dict | None,
                 project_id: int | None, request: str, session_id: str | None = None) -> None:
        self.conn = conn
        self.run_id = run_id
        self.seq = 0
        self.finished = False
        actor = actor or {}
        with db.tx(conn):
            db.insert(conn, "ai_runs", {"run_id": run_id, "ts": db.ts(), "source": source,
                                        "actor_id": actor.get("id"), "actor_label": actor.get("full_name"),
                                        "project_id": project_id, "request": request[:8000], "session_id": session_id})

    def step(self, kind: str, content: dict, *, agent: str | None = None, tool: str | None = None,
             proposal_id: int | None = None, model: str | None = None) -> None:
        if self.finished:
            return
        self.seq += 1
        with db.tx(self.conn):
            db.insert(self.conn, "ai_steps", {
                "run_id": self.run_id, "seq": self.seq, "ts": db.ts(), "agent": agent, "kind": kind,
                "tool": tool, "proposal_id": proposal_id, "model": model,
                "content": json.dumps(_clip(content), ensure_ascii=False, default=str)})

    def finish(self, *, answer: str, mode: str, agents: list[str] | None = None,
               language: str | None = None) -> int | None:
        """Seal the trace. Returns the log entry id when the run produced proposals."""
        if self.finished:
            return None
        self.step("answer", {"text": answer})
        self.finished = True
        digest = compute_digest(self.conn, self.run_id)
        counts = proposal_counts(self.conn, self.run_id)
        log_id = None
        if counts["total"]:
            run = db.row(self.conn, "SELECT * FROM ai_runs WHERE run_id = ?", (self.run_id,))
            text = t("log_ai_run", config.DEFAULT_LANG, run=self.run_id, source=run["source"],
                     request=" ".join(run["request"].split())[:110], n=counts["total"],
                     done=counts["executed"], wait=counts["pending"], blocked=counts["blocked"] + counts["failed"],
                     rejected=counts["rejected"], h=digest[:12])
            log_id = logbook.add(self.conn, "ai", text, project_id=run["project_id"], actor_id=run["actor_id"],
                                 actor_label=run["actor_label"] or "Łącznik AI",
                                 data={"run_id": self.run_id, "trace_sha256": digest, "steps": self.seq})
        with db.tx(self.conn):
            self.conn.execute("""UPDATE ai_runs SET finished_at = ?, answer = ?, mode = ?, agents = ?, language = ?,
                                 digest = ?, log_id = ? WHERE run_id = ?""",
                              (db.ts(), answer[:8000], mode, json.dumps(agents or []), language, digest, log_id,
                               self.run_id))
        return log_id


def maybe_step(trace: Trace | None, kind: str, content: dict, **kw) -> None:
    if trace is not None:
        trace.step(kind, content, **kw)


def compute_digest(conn: sqlite3.Connection, run_id: str) -> str:
    run = db.row(conn, "SELECT run_id, request FROM ai_runs WHERE run_id = ?", (run_id,)) or {}
    steps = db.rows(conn, """SELECT seq, ts, agent, kind, tool, proposal_id, model, content FROM ai_steps
                             WHERE run_id = ? ORDER BY seq""", (run_id,))
    payload = json.dumps({"run_id": run.get("run_id"), "request": run.get("request"), "steps": steps},
                         ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def proposal_counts(conn: sqlite3.Connection, run_id: str) -> dict[str, int]:
    counts = {"total": 0, "executed": 0, "pending": 0, "blocked": 0, "failed": 0, "rejected": 0, "draft": 0}
    for r in db.rows(conn, "SELECT status, COUNT(*) AS n FROM proposals WHERE run_id = ? GROUP BY status", (run_id,)):
        counts[r["status"]] = r["n"]
        counts["total"] += r["n"]
    return counts


def check(conn: sqlite3.Connection, run: dict) -> dict:
    """Is the trace unchanged since it was sealed? Compares the recomputed digest with the
    stored one and with the copy inside the hash-chained log entry."""
    if not run.get("digest"):
        return {"state": "open"}
    now = compute_digest(conn, run["run_id"])
    if not run.get("log_id"):
        return {"state": "ok" if now == run["digest"] else "bad", "anchored": False, "digest": now}
    entry = db.row(conn, "SELECT data FROM log WHERE id = ?", (run["log_id"],))
    logged = (json.loads(entry["data"]) if entry and entry["data"] else {}).get("trace_sha256")
    chain = logbook.verify_chain(conn)
    ok = now == run["digest"] == logged and chain["ok"]
    return {"state": "ok" if ok else "bad", "anchored": True, "digest": now, "log_id": run["log_id"],
            "chain_ok": chain["ok"]}


def get_run(conn: sqlite3.Connection, run_id: str) -> dict | None:
    run = db.row(conn, "SELECT * FROM ai_runs WHERE run_id = ?", (run_id,))
    if not run:
        return None
    run["agents_list"] = json.loads(run["agents"] or "[]")
    run["steps"] = []
    for s in db.rows(conn, "SELECT * FROM ai_steps WHERE run_id = ? ORDER BY seq", (run_id,)):
        s["data"] = json.loads(s["content"])
        run["steps"].append(s)
    run["counts"] = proposal_counts(conn, run_id)
    run["integrity"] = check(conn, run)
    return run


def listing(conn: sqlite3.Connection, limit: int = 60) -> list[dict]:
    runs = db.rows(conn, "SELECT * FROM ai_runs ORDER BY ts DESC, rowid DESC LIMIT ?", (limit,))
    for r in runs:
        r["agents_list"] = json.loads(r["agents"] or "[]")
        r["counts"] = proposal_counts(conn, r["run_id"])
    return runs


def export(conn: sqlite3.Connection, run_id: str) -> dict | None:
    run = get_run(conn, run_id)
    if not run:
        return None
    from . import proposals
    return {"run": {k: v for k, v in run.items() if k not in ("steps", "agents")},
            "steps": [{k: s[k] for k in ("seq", "ts", "agent", "kind", "tool", "proposal_id", "model", "data")}
                      for s in run["steps"]],
            "proposals_now": [{k: p[k] for k in ("id", "tool", "summary", "status", "risk", "rationale",
                                                 "args_obj", "guard_list", "verdict_list", "decided_by")}
                              for p in proposals.listing(conn, run_id=run_id, limit=200)]}
