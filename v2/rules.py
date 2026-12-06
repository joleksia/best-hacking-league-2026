"""Fatigue: how tired a person is now, and how tired they would be after working until a given time.

Formula (docs/TREE.md 7.1):
    fatigue % = 100 x max(hours_24h / max_hours_24h, continuous_h / max_continuous_h, (self - 1) / 4)

- hours_24h: hours on duty in the last 24 h (duty_log intervals, the open one counts until now);
- continuous_h: hours since the last pause of at least break_min_h;
- self: self-reported tiredness 1..5, used if reported in the last 12 h and the self_report setting is on.
The score is not capped at 100, so 125 % means "a quarter over the limit"; the UI clamps the bar, not the number.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from . import clock, db

Interval = tuple[datetime, datetime]


def _intervals(conn: sqlite3.Connection, person_id: int, until: datetime) -> list[Interval]:
    out = []
    for r in conn.execute("SELECT started, ended FROM duty_log WHERE person_id = ? AND started < ? "
                          "AND (ended IS NULL OR ended > ?) ORDER BY started",
                          (person_id, clock.iso(until), clock.iso(until - timedelta(hours=48)))):
        start = clock.parse(r["started"])
        end = clock.parse(r["ended"]) if r["ended"] else until
        out.append((start, min(end, until)))
    return out


def _merge(intervals: list[Interval], gap_h: float) -> list[Interval]:
    """Join intervals separated by less than gap_h (a short pause is not a break)."""
    merged: list[list[datetime]] = []
    for s, e in sorted(intervals):
        if merged and (s - merged[-1][1]).total_seconds() / 3600 < gap_h:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(s, e) for s, e in merged]


def _metrics(conn: sqlite3.Connection, person_id: int, intervals: list[Interval], at: datetime) -> dict:
    day_start = at - timedelta(hours=24)
    hours_24h = sum(max(0.0, (min(e, at) - max(s, day_start)).total_seconds() / 3600) for s, e in intervals)
    blocks = _merge(intervals, db.rule(conn, "break_min_h"))
    continuous = 0.0
    if blocks and blocks[-1][1] >= at - timedelta(seconds=1):
        continuous = (at - blocks[-1][0]).total_seconds() / 3600
    p = conn.execute("SELECT self_tired, self_tired_at FROM people WHERE id = ?", (person_id,)).fetchone()
    self_level = None
    if (db.rule(conn, "self_report") and p and p["self_tired"] and p["self_tired_at"]
            and clock.parse(p["self_tired_at"]) > at - timedelta(hours=12)):
        self_level = p["self_tired"]
    parts = {"hours_24h": hours_24h / db.rule(conn, "max_hours_24h"),
             "continuous": continuous / db.rule(conn, "max_continuous_h"),
             "self": (self_level - 1) / 4 if self_level else 0.0}
    reason = max(parts, key=parts.get)
    return {"pct": round(100 * max(parts.values())), "hours_24h": round(hours_24h, 1),
            "continuous_h": round(continuous, 1), "self": self_level, "reason": reason}


def fatigue(conn: sqlite3.Connection, person_id: int, at: datetime | None = None) -> dict:
    """Fatigue now (or at `at`): {pct, hours_24h, continuous_h, self, reason, level}."""
    at = at or clock.now()
    m = _metrics(conn, person_id, _intervals(conn, person_id, at), at)
    m["level"] = level(conn, m["pct"])
    return m


def projected(conn: sqlite3.Connection, person_id: int, until: datetime, now: datetime | None = None) -> dict:
    """Fatigue at `until` if the person is on duty from now until then (continuing their current duty or starting
    a new one now)."""
    now = now or clock.now()
    intervals = _intervals(conn, person_id, now)
    if intervals and intervals[-1][1] >= now - timedelta(seconds=1):
        intervals[-1] = (intervals[-1][0], until)
    else:
        intervals.append((now, until))
    m = _metrics(conn, person_id, intervals, until)
    m["level"] = level(conn, m["pct"])
    return m


def level(conn: sqlite3.Connection, pct: float) -> str:
    """'ok' < warn (80) <= 'warn' < release (100) <= 'release'. assign_max (90) is checked separately."""
    if pct >= db.rule(conn, "fatigue_release"):
        return "release"
    if pct >= db.rule(conn, "fatigue_warn"):
        return "warn"
    return "ok"
