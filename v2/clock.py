"""One clock for the whole app, so tests and the demo can move time. Naive UTC, second precision."""
from __future__ import annotations

from datetime import datetime, timezone

_fixed: datetime | None = None


def now() -> datetime:
    if _fixed is not None:
        return _fixed
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def set_now(value: datetime | None) -> None:
    """Freeze the clock (tests, demo time travel); None returns to real time."""
    global _fixed
    _fixed = value


def iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S")


def parse(s: str) -> datetime:
    return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")
