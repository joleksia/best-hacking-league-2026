"""SQLite access helpers. One connection per request/thread; WAL mode lets the web
server, the autopilot thread and the ACP agent process share the same file."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from . import config

TS_FMT = "%Y-%m-%d %H:%M:%S"


# ---------------------------------------------------------------- time helpers
_NOW_OVERRIDE: datetime | None = None


def utcnow() -> datetime:
    if _NOW_OVERRIDE is not None:
        return _NOW_OVERRIDE
    return datetime.now(timezone.utc).replace(microsecond=0)


@contextlib.contextmanager
def frozen_time(dt: datetime) -> Iterator[None]:
    """Run code as if it were `dt` (used by the demo seed to write a past history in order)."""
    global _NOW_OVERRIDE
    old = _NOW_OVERRIDE
    _NOW_OVERRIDE = dt.astimezone(timezone.utc).replace(microsecond=0)
    try:
        yield
    finally:
        _NOW_OVERRIDE = old


def ts(dt: datetime | None = None) -> str:
    """Format a datetime as the UTC string stored in the database."""
    dt = dt or utcnow()
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime(TS_FMT)


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.strip().replace("T", " ")
    if value.endswith("Z"):
        value = value[:-1]
    if "+" in value[10:]:
        value = value[: 10 + value[10:].index("+")]
    try:
        dt = datetime.strptime(value[:19], TS_FMT)
    except ValueError:
        dt = datetime.strptime(value[:10], "%Y-%m-%d")
    return dt.replace(tzinfo=timezone.utc)


def hours_from_now(h: float) -> str:
    return ts(utcnow() + timedelta(hours=h))


# ---------------------------------------------------------------- connection
def connect(path: str | Path | None = None) -> sqlite3.Connection:
    path = Path(path or config.DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 15000")
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    except sqlite3.OperationalError:
        pass
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    schema = (config.PACKAGE_DIR / "schema.sql").read_text(encoding="utf-8")
    conn.executescript(schema)


@contextlib.contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Write transaction. Re-entrant: nested calls join the outer transaction.
    BEGIN IMMEDIATE takes the write lock up front, which keeps the log hash chain
    consistent when several processes write at once."""
    if conn.in_transaction:
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def rows(conn: sqlite3.Connection, sql: str, params: Iterable[Any] | dict = ()) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def row(conn: sqlite3.Connection, sql: str, params: Iterable[Any] | dict = ()) -> dict | None:
    r = conn.execute(sql, params).fetchone()
    return dict(r) if r else None


def scalar(conn: sqlite3.Connection, sql: str, params: Iterable[Any] | dict = ()) -> Any:
    r = conn.execute(sql, params).fetchone()
    return r[0] if r else None


# timestamp columns filled from utcnow() (not SQLite's clock), so the seed's frozen time applies
_TS_COLUMNS = {
    "tasks": ("created_at", "updated_at"), "stock_moves": ("ts",), "notifications": ("ts",), "proposals": ("ts",),
    "occupancy_reports": ("ts",), "sites": ("opened_at",), "shift_assignments": ("assigned_at",),
    "certificates": ("created_at",), "reservations": ("created_at",), "trainings": ("created_at",),
    "people": ("created_at",), "projects": ("created_at",), "reports": ("ts",), "stock_lots": ("received_at",),
    "chat_messages": ("ts",), "sessions": ("created_at",),
}


def insert(conn: sqlite3.Connection, table: str, values: dict) -> int:
    values = dict(values)
    for col in _TS_COLUMNS.get(table, ()):
        values.setdefault(col, ts())
    cols = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    cur = conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(values.values()))
    return int(cur.lastrowid)


def update(conn: sqlite3.Connection, table: str, row_id: int, values: dict) -> None:
    sets = ", ".join(f"{k} = ?" for k in values)
    conn.execute(f"UPDATE {table} SET {sets} WHERE id = ?", [*values.values(), row_id])


# ---------------------------------------------------------------- settings
def get_setting(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    v = scalar(conn, "SELECT value FROM settings WHERE key = ?", (key,))
    return default if v is None else str(v)


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


# ---------------------------------------------------------------- PIN hashing
def hash_pin(pin: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(8)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt.encode(), 100_000).hex()
    return f"{salt}${digest}"


def check_pin(pin: str, stored: str) -> bool:
    try:
        salt, _ = stored.split("$", 1)
    except ValueError:
        return False
    return secrets.compare_digest(hash_pin(pin, salt), stored)


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)


def backup(conn: sqlite3.Connection, reason: str = "manual") -> Path:
    """Consistent online copy of the database (sqlite backup API), versioned by time."""
    config.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    safe_reason = "".join(c if c.isalnum() or c in "-_" else "-" for c in reason)[:40]
    target = config.BACKUP_DIR / f"lacznik-{utcnow().strftime('%Y%m%d-%H%M%S')}-{safe_reason}.db"
    dest = sqlite3.connect(str(target))
    with dest:
        conn.backup(dest)
    dest.close()
    # keep the newest 30 backups
    files = sorted(config.BACKUP_DIR.glob("lacznik-*.db"))
    for old in files[:-30]:
        with contextlib.suppress(OSError):
            os.remove(old)
    return target
