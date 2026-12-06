"""Shared pieces of every tool: the registry, the error type, the actor check and the hash-chained log.

Every tool is a plain function `fn(conn, actor, ...)` registered with @tool. Its docstring follows one shape, so the
registry can turn it into the model's tool list, the help page and the test checklist:

    One line: what it does.

    Recipe: the recipe that covers the usual goal (rule 2 in docs/TREE.md), or "-" for recipes themselves.
    Needs: preconditions; the tool raises ToolError when one fails and changes nothing.
    Does: the changes it makes, in order.
    Logs: what it writes to the log.

Tools never open their own transaction: the caller (a recipe, a route) wraps them in db.tx, so a recipe is all or
nothing. `actor` is the person row as a dict, or None for the autopilot.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any, Callable

from .. import clock


class ToolError(Exception):
    """A precondition failed. The message is shown to the user, so it says what is wrong and what to do."""


@dataclass
class ToolInfo:
    name: str
    fn: Callable
    kind: str                     # 'atomic' | 'read' | 'recipe'
    risk: str                     # 'low' | 'medium' | 'high'
    domain: str
    doc: str = field(default="")


REGISTRY: dict[str, ToolInfo] = {}
# What a volunteer may call (the tools check the rest: only their own person, lead of the task). TREE rule 5.
VOLUNTEER_TOOLS = {"release", "person_set_duty", "person_report_tired", "complete_task"}


def tool(name: str, *, kind: str = "atomic", risk: str = "low", domain: str = "") -> Callable:
    def wrap(fn: Callable) -> Callable:
        if name in REGISTRY:
            raise RuntimeError(f"tool {name} registered twice")
        REGISTRY[name] = ToolInfo(name, fn, kind, risk, domain or fn.__module__.rsplit(".", 1)[-1],
                                  (fn.__doc__ or "").strip())
        return fn
    return wrap


# ---------------------------------------------------------------- actor
def is_supervisor(actor: dict | None) -> bool:
    """None = the autopilot, which acts with supervisor rights inside the tree."""
    return actor is None or actor.get("role") == "supervisor"


def require_supervisor(actor: dict | None) -> None:
    if not is_supervisor(actor):
        raise ToolError("Only a supervisor can do this.")


def require_self_or_supervisor(actor: dict | None, person_id: int) -> None:
    if not is_supervisor(actor) and actor.get("id") != person_id:
        raise ToolError("Volunteers can change only their own status. Ask a supervisor.")


# ---------------------------------------------------------------- rows
def row(conn: sqlite3.Connection, sql: str, args: tuple = ()) -> dict | None:
    r = conn.execute(sql, args).fetchone()
    return dict(r) if r else None


def rows(conn: sqlite3.Connection, sql: str, args: tuple = ()) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def must(conn: sqlite3.Connection, table: str, id_: int, what: str) -> dict:
    r = row(conn, f"SELECT * FROM {table} WHERE id = ?", (id_,))
    if not r:
        raise ToolError(f"{what} #{id_} does not exist.")
    return r


# ---------------------------------------------------------------- hash-chained log
def _hash(prev: str, ts: str, actor_id: Any, incident_id: Any, kind: str, text: str, data: str | None) -> str:
    payload = json.dumps([prev, ts, actor_id, incident_id, kind, text, data], ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def log(conn: sqlite3.Connection, actor: dict | None, kind: str, text: str, *, incident_id: int | None = None,
        data: dict | None = None) -> int:
    """Append one entry (English text). Each entry's hash covers the previous hash, so editing or deleting an
    entry breaks every hash after it (verify_log finds where)."""
    last = conn.execute("SELECT hash FROM log ORDER BY id DESC LIMIT 1").fetchone()
    prev = last["hash"] if last else "genesis"
    ts = clock.iso(clock.now())
    actor_id = actor.get("id") if actor else None
    blob = json.dumps(data, ensure_ascii=False, sort_keys=True, default=str) if data else None
    h = _hash(prev, ts, actor_id, incident_id, kind, text, blob)
    return conn.execute("INSERT INTO log(ts, actor_id, incident_id, kind, text, data, prev_hash, hash) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (ts, actor_id, incident_id, kind, text, blob, prev, h)).lastrowid


def verify_log(conn: sqlite3.Connection) -> dict:
    """{'ok': True, 'checked': n} or {'ok': False, 'first_bad_id': id}."""
    prev = "genesis"
    n = 0
    for r in conn.execute("SELECT * FROM log ORDER BY id"):
        if r["prev_hash"] != prev or r["hash"] != _hash(prev, r["ts"], r["actor_id"], r["incident_id"], r["kind"],
                                                        r["text"], r["data"]):
            return {"ok": False, "first_bad_id": r["id"], "checked": n}
        prev = r["hash"]
        n += 1
    return {"ok": True, "checked": n}
