"""The decision tree's adjustable variables (docs/TREE.md 10, 10a) and the fatigue presets (TREE 8).

The Settings → Decision tree page is drawn from BRANCHES: one box per branch of the tree, with its variables, their
current values and allowed ranges. Only these values are editable; the order of steps stays in code.
Every change goes through set_value, which checks the range and the cross-rules and logs old -> new.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from . import db
from .tools.base import ToolError, log, require_supervisor


@dataclass(frozen=True)
class Var:
    key: str
    label: str                    # English; the UI translates by key
    unit: str
    lo: float | None = None
    hi: float | None = None
    choices: tuple[str, ...] = ()
    help: str = ""


BRANCHES: list[tuple[str, str, list[Var]]] = [
    ("fatigue", "Fatigue limits (TREE 7.1)", [
        Var("max_hours_24h", "Max hours in any 24 h", "h", 4, 24),
        Var("max_continuous_h", "Max hours non-stop", "h", 1, 16),
        Var("break_min_h", "A pause this long is a break", "h", 0.25, 4),
        Var("min_rest_h", "Minimum rest after release", "h", 0.5, 12),
        Var("self_report", "Count self-reported tiredness", "", choices=("1", "0")),
    ]),
    ("thresholds", "Fatigue thresholds", [
        Var("fatigue_warn", "Warn supervisors at", "%", 50, 150),
        Var("assign_max", "No new assignment above (unless forced)", "%", 50, 150),
        Var("fatigue_release", "Release automatically at (autopilot mode)", "%", 60, 200),
    ]),
    ("big", "Big changes: warn and need force (TREE rule 1)", [
        Var("big_release_share", "Releasing more than this share of a project's people", "share", 0.1, 1),
        Var("big_assign_hours", "Assigning someone with this many hours in 24 h", "h", 4, 24),
    ]),
    ("crisis", "Nobody left to replace (TREE 7.2)", [
        Var("crisis_min_share", "Keep at least this share of a task's headcount", "share", 0.1, 1),
        Var("crisis_rotation_h", "Swap people on duty every", "h", 1, 8, help="2 to 4 h recommended"),
        Var("exhausted_share", "'Staff exhausted' alert when this share is tired", "share", 0.1, 1),
    ]),
    ("tasks", "Task time frames (TREE 4)", [
        Var("task_grace_min", "Wait for an answer to a check card", "min", 5, 240),
        Var("taper_step_min", "Wind-down: release one person every", "min", 5, 240),
        Var("completion_every_h", "Group missing information into one task every", "h", 1, 72),
    ]),
    ("autopilot", "Autopilot", [
        Var("autonomy", "Mode", "", choices=("autopilot", "assisted", "manual")),
        Var("autopilot_every_min", "Run every", "min", 1, 60),
    ]),
]
VARS: dict[str, Var] = {v.key: v for _, _, vs in BRANCHES for v in vs}

# TREE 8, accepted by Jakub on 6 Dec: only what the work demands differs from the default.
PRESET_KEYS = ("max_hours_24h", "max_continuous_h", "min_rest_h", "fatigue_warn", "assign_max", "fatigue_release")
PRESETS: dict[str, dict[str, float]] = {
    "default":    dict(max_hours_24h=12, max_continuous_h=8, min_rest_h=1, fatigue_warn=80, assign_max=90, fatigue_release=100),
    "flood":      dict(max_hours_24h=12, max_continuous_h=6, min_rest_h=1, fatigue_warn=80, assign_max=90, fatigue_release=100),
    "fire":       dict(max_hours_24h=10, max_continuous_h=4, min_rest_h=1, fatigue_warn=75, assign_max=85, fatigue_release=100),
    "earthquake": dict(max_hours_24h=12, max_continuous_h=6, min_rest_h=1, fatigue_warn=80, assign_max=90, fatigue_release=100),
    "accident":   dict(max_hours_24h=12, max_continuous_h=8, min_rest_h=1, fatigue_warn=80, assign_max=90, fatigue_release=100),
    "derailment": dict(max_hours_24h=12, max_continuous_h=6, min_rest_h=1, fatigue_warn=80, assign_max=90, fatigue_release=100),
    "refugees":   dict(max_hours_24h=12, max_continuous_h=8, min_rest_h=1, fatigue_warn=80, assign_max=90, fatigue_release=100),
}


def _value(conn: sqlite3.Connection, key: str) -> str:
    r = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return r["value"] if r else db.DEFAULT_SETTINGS[key]


def _check(var: Var, value: str) -> str:
    if var.choices:
        if value not in var.choices:
            raise ToolError(f"{var.label}: choose one of {', '.join(var.choices)}.")
        return value
    try:
        num = float(value)
    except ValueError:
        raise ToolError(f"{var.label}: '{value}' is not a number.") from None
    if (var.lo is not None and num < var.lo) or (var.hi is not None and num > var.hi):
        raise ToolError(f"{var.label}: must be between {var.lo:g} and {var.hi:g} {var.unit}.")
    return f"{num:g}"


def _cross_check(values: dict[str, float]) -> None:
    if not values["fatigue_warn"] <= values["assign_max"] <= values["fatigue_release"]:
        raise ToolError("Thresholds must keep the order: warn <= no new assignment <= release.")
    if values["max_continuous_h"] > values["max_hours_24h"]:
        raise ToolError("Max hours non-stop cannot be more than max hours in 24 h.")


def set_values(conn: sqlite3.Connection, actor: dict | None, changes: dict[str, str], why: str = "") -> dict:
    """Change several variables at once (one form submit, or a preset). Checks ranges and cross-rules on the
    resulting set, writes them, logs one entry with old -> new. Caller holds the transaction."""
    require_supervisor(actor)
    unknown = [k for k in changes if k not in VARS]
    if unknown:
        raise ToolError(f"Unknown setting: {', '.join(unknown)}.")
    new = {k: _check(VARS[k], str(v)) for k, v in changes.items()}
    numeric = {k: float(new.get(k, _value(conn, k))) for k in
               ("fatigue_warn", "assign_max", "fatigue_release", "max_continuous_h", "max_hours_24h")}
    _cross_check(numeric)
    diff = {k: (_value(conn, k), v) for k, v in new.items() if _value(conn, k) != v}
    for k, (_, v) in diff.items():
        db.set_rule(conn, k, v)
    if diff:
        text = "Settings changed: " + ", ".join(f"{k} {a} -> {b}" for k, (a, b) in diff.items())
        log(conn, actor, "settings", text + (f" ({why})" if why else ""), data={"diff": diff})
    return {"changed": {k: b for k, (_, b) in diff.items()}}


def apply_preset(conn: sqlite3.Connection, actor: dict | None, name: str) -> dict:
    """Apply a fatigue preset (TREE 8); the values stay editable afterwards. Caller holds the transaction."""
    if name not in PRESETS:
        raise ToolError(f"No preset called {name}. Presets: {', '.join(PRESETS)}.")
    out = set_values(conn, actor, {k: f"{v:g}" for k, v in PRESETS[name].items()}, why=f"preset {name}")
    db.set_rule(conn, "preset", name)
    return out


def tree(conn: sqlite3.Connection) -> list[dict]:
    """What the Settings → Decision tree page draws: branches with variables and current values."""
    preset = _value(conn, "preset")
    return [{"id": bid, "title": title, "vars": [
        {"key": v.key, "label": v.label, "unit": v.unit, "lo": v.lo, "hi": v.hi, "choices": v.choices,
         "help": v.help, "value": _value(conn, v.key),
         "preset_value": (f"{PRESETS[preset][v.key]:g}" if preset in PRESETS and v.key in PRESETS[preset] else None)}
        for v in vs]} for bid, title, vs in BRANCHES]
