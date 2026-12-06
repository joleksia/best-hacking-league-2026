"""In-app notifications. Phones on the local network poll /api/notifications."""
from __future__ import annotations

import sqlite3
from typing import Iterable

from .. import db
from ..i18n import t


def send(conn: sqlite3.Connection, person_ids: Iterable[int], key: str, *, level: str = "info",
         link: str | None = None, log_id: int | None = None, **kw) -> list[int]:
    """Send a translated notification (i18n key `key` + `key`_body) to each person in their own language."""
    ids = []
    with db.tx(conn):
        for pid in sorted({int(p) for p in person_ids if p}):
            lang = db.scalar(conn, "SELECT ui_lang FROM people WHERE id = ?", (pid,)) or "pl"
            ids.append(db.insert(conn, "notifications", {
                "person_id": pid, "level": level, "title": t(key, lang, **kw),
                "body": t(key + "_body", lang, **kw), "link": link, "log_id": log_id,
            }))
    return ids


def send_text(conn: sqlite3.Connection, person_ids: Iterable[int], title: str, body: str, *,
              level: str = "info", link: str | None = None, log_id: int | None = None) -> list[int]:
    """Send a free-text notification (e.g. a message written by an operator or an agent)."""
    ids = []
    with db.tx(conn):
        for pid in sorted({int(p) for p in person_ids if p}):
            ids.append(db.insert(conn, "notifications", {
                "person_id": pid, "level": level, "title": title[:200], "body": body[:2000],
                "link": link, "log_id": log_id,
            }))
    return ids


def supervisor_ids(conn: sqlite3.Connection, project_id: int | None = None) -> list[int]:
    """Who must hear about alerts: the project's supervisors, or every supervisor if the project has none."""
    if project_id:
        ids = [r["person_id"] for r in db.rows(conn, """SELECT ps.person_id FROM project_supervisors ps
                                                        JOIN people p ON p.id = ps.person_id
                                                        WHERE ps.project_id = ? AND p.active = 1""", (project_id,))]
        if ids:
            return ids
    return [r["id"] for r in db.rows(conn, "SELECT id FROM people WHERE active = 1 AND role = 'supervisor'")]


def unread(conn: sqlite3.Connection, person_id: int, limit: int = 30) -> list[dict]:
    return db.rows(conn, "SELECT * FROM notifications WHERE person_id = ? AND read_at IS NULL "
                         "ORDER BY id DESC LIMIT ?", (person_id, limit))


def recent(conn: sqlite3.Connection, person_id: int, limit: int = 50) -> list[dict]:
    return db.rows(conn, "SELECT * FROM notifications WHERE person_id = ? ORDER BY id DESC LIMIT ?",
                   (person_id, limit))


def mark_read(conn: sqlite3.Connection, person_id: int, ids: Iterable[int] | None = None) -> None:
    with db.tx(conn):
        if ids is None:
            conn.execute("UPDATE notifications SET read_at = ? WHERE person_id = ? AND read_at IS NULL",
                         (db.ts(), person_id))
        else:
            for nid in ids:
                conn.execute("UPDATE notifications SET read_at = ? WHERE id = ? AND person_id = ?",
                             (db.ts(), int(nid), person_id))
