"""Project log with a SHA-256 hash chain ("black box").

Each entry stores prev_hash and hash = sha256(prev_hash | canonical fields).
Changing any stored field of any past entry makes verify_chain() report the first
broken id. Reports and AI summaries cite entries as [#id].
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from . import db

GENESIS = "0" * 64
KINDS = ("comm", "status", "task", "people", "resource", "shelter", "training", "ai", "system")


def _digest(prev_hash: str, entry: dict) -> str:
    payload = json.dumps(
        [entry["id"], entry["ts"], entry["project_id"], entry["kind"], entry["actor_id"],
         entry["actor_label"], entry["text"], entry["data"]],
        ensure_ascii=False, separators=(",", ":"),
    )
    return hashlib.sha256((prev_hash + "|" + payload).encode("utf-8")).hexdigest()


def add(conn: sqlite3.Connection, kind: str, text: str, *, project_id: int | None = None,
        actor_id: int | None = None, actor_label: str | None = None, data: Any = None) -> int:
    if kind not in KINDS:
        raise ValueError(f"unknown log kind {kind!r}")
    with db.tx(conn):
        last = db.row(conn, "SELECT id, hash FROM log ORDER BY id DESC LIMIT 1")
        prev_hash = last["hash"] if last else GENESIS
        new_id = (last["id"] + 1) if last else 1
        if actor_label is None:
            if actor_id:
                actor_label = db.scalar(conn, "SELECT full_name FROM people WHERE id = ?", (actor_id,)) or f"#{actor_id}"
            else:
                actor_label = "system"
        entry = {
            "id": new_id, "ts": db.ts(), "project_id": project_id, "kind": kind,
            "actor_id": actor_id, "actor_label": actor_label, "text": text.strip(),
            "data": db.dumps(data) if data is not None else None,
        }
        entry["prev_hash"] = prev_hash
        entry["hash"] = _digest(prev_hash, entry)
        db.insert(conn, "log", entry)
    return new_id


def verify_chain(conn: sqlite3.Connection) -> dict:
    """Recompute every hash. Returns {'ok': bool, 'checked': n, 'first_bad_id': id|None}."""
    prev = GENESIS
    n = 0
    for r in conn.execute("SELECT * FROM log ORDER BY id"):
        e = dict(r)
        n += 1
        if e["prev_hash"] != prev or _digest(prev, e) != e["hash"]:
            return {"ok": False, "checked": n, "first_bad_id": e["id"]}
        prev = e["hash"]
    return {"ok": True, "checked": n, "first_bad_id": None, "head": prev}


def entries(conn: sqlite3.Connection, project_id: int | None = None, kinds: list[str] | None = None,
            since_id: int = 0, limit: int = 500, include_global: bool = True) -> list[dict]:
    sql = "SELECT * FROM log WHERE id > ?"
    params: list[Any] = [since_id]
    if project_id is not None:
        sql += " AND (project_id = ?" + (" OR project_id IS NULL)" if include_global else ")")
        params.append(project_id)
    if kinds:
        sql += f" AND kind IN ({','.join('?' for _ in kinds)})"
        params += kinds
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    out = db.rows(conn, sql, params)
    out.reverse()
    return out
