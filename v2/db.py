"""Database access: one SQLite file, the schema in schema.sql, a transaction helper and the settings."""
from __future__ import annotations

import csv
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA = Path(__file__).with_name("schema.sql")
SHELTERS = Path(__file__).with_name("shelters_warsaw.csv")     # PSP refuge points, Warsaw only (Q2)
DATA_DIR = Path(os.environ.get("LACZNIK_V2_DATA_DIR", Path(__file__).resolve().parent / "data"))

# Fatigue rules and switches; see docs/TREE.md section 10. Stored as text, read with rule().
DEFAULT_SETTINGS = {
    "max_hours_24h": "12",
    "max_continuous_h": "8",
    "break_min_h": "1",
    "min_rest_h": "1",
    "fatigue_warn": "80",
    "assign_max": "90",
    "fatigue_release": "100",
    "self_report": "1",
    "exhausted_share": "0.5",
    "task_grace_min": "30",
    "taper_step_min": "30",
    "completion_every_h": "12",
    "autopilot_every_min": "5",
    "autonomy": "autopilot",
    "preset": "default",
    "cloud_off": "0",
    "big_release_share": "0.7",
    "big_assign_hours": "12",
    "crisis_min_share": "0.3",
    "crisis_rotation_h": "2",
}


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    """Open the database, create the tables if needed and fill missing settings with defaults."""
    if path is None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        path = DATA_DIR / "lacznik.db"
    conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    conn.executemany("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", DEFAULT_SETTINGS.items())
    if not conn.execute("SELECT 1 FROM shelters LIMIT 1").fetchone() and SHELTERS.exists():
        with SHELTERS.open(encoding="utf-8") as f:
            rows = csv.DictReader(line for line in f if not line.startswith("#"))
            data = [(r["id"], float(r["lat"]), float(r["lon"]), r["address"], r["availability"]) for r in rows]
        with tx(conn):       # one transaction, not 302 commits
            conn.executemany("INSERT OR IGNORE INTO shelters VALUES (?, ?, ?, ?, ?)", data)
    return conn


@contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """One write transaction: everything inside happens, or nothing does."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def rule(conn: sqlite3.Connection, key: str) -> float:
    """A numeric setting, e.g. rule(conn, 'max_hours_24h') -> 12.0."""
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return float(row["value"] if row else DEFAULT_SETTINGS[key])


def set_rule(conn: sqlite3.Connection, key: str, value: str) -> None:
    if key not in DEFAULT_SETTINGS:
        raise KeyError(f"unknown setting {key}")
    conn.execute("INSERT INTO settings(key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))
