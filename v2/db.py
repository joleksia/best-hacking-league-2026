"""Database access: one SQLite file, the schema in schema.sql, a transaction helper and the settings."""
from __future__ import annotations

import csv
import gzip
import math
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA = Path(__file__).with_name("schema.sql")
# PSP refuge points: all of Poland (87,806, docs/DATASETS.md); the Warsaw subset is the fallback (and the tests' file)
SHELTERS = Path(__file__).with_name("shelters_poland.csv.gz")
SHELTERS_FALLBACK = Path(__file__).with_name("shelters_warsaw.csv")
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
    load_shelters(conn)
    return conn


def shelter_file() -> Path | None:
    return next((f for f in (SHELTERS, SHELTERS_FALLBACK) if f.exists()), None)


def load_shelters(conn: sqlite3.Connection) -> int:
    """Load the PSP file once per database. A database that holds an older or smaller file (e.g. v2's first 302
    Warsaw points) gets the missing points added; points are never deleted. Returns the number of rows added."""
    src = shelter_file()
    if not src:
        return 0
    done = conn.execute("SELECT value FROM settings WHERE key = 'state:shelters_source'").fetchone()
    if done and done[0] == src.name:
        return 0
    opener = gzip.open if src.suffix == ".gz" else open
    with opener(src, "rt", encoding="utf-8") as f:
        reader = csv.DictReader(line for line in f if not line.startswith("#"))
        data = [(r["id"], float(r["lat"]), float(r["lon"]), r["address"], r["availability"]) for r in reader]
    with tx(conn):           # one transaction, not one commit per point
        before = conn.execute("SELECT COUNT(*) FROM shelters").fetchone()[0]
        conn.executemany("INSERT OR IGNORE INTO shelters VALUES (?, ?, ?, ?, ?)", data)
        added = conn.execute("SELECT COUNT(*) FROM shelters").fetchone()[0] - before
        conn.execute("INSERT INTO settings(key, value) VALUES ('state:shelters_source', ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (src.name,))
    return added


def km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in km (haversine)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(a))


def nearest_shelters(conn: sqlite3.Connection, lat: float, lon: float, n: int = 3, only_24h: bool = True,
                     radius_km: float = 30) -> list[dict]:
    """The n nearest PSP points (24 h ones by default) within radius_km, nearest first, with the distance."""
    dlat = radius_km / 111.0
    dlon = radius_km / (111.0 * max(0.2, math.cos(math.radians(lat))))
    sql = ("SELECT id, lat, lon, address, availability FROM shelters WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?"
           + (" AND availability = 'Całodobowa'" if only_24h else ""))
    found = []
    for r in conn.execute(sql, (lat - dlat, lat + dlat, lon - dlon, lon + dlon)):
        d = km(lat, lon, r["lat"], r["lon"])
        if d <= radius_km:
            found.append({**dict(r), "km": round(d, 1)})
    return sorted(found, key=lambda x: x["km"])[:n]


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
