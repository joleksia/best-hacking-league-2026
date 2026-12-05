"""Autopilot: watches the situation and acts within the autonomy policy.

Every cycle (default 5 min, or on demand):
1. compute alerts (fatigue, supplies, expiry, generators, urgent tasks, full sites);
2. notify staff about new critical alerts (once per alert per 2 h);
3. if alerts changed and a planner model is reachable: run the relevant agents with the
   alerts and the rule planner's suggestions as hints;
   otherwise (offline / forced rule mode): turn the rule planner's suggestions into proposals;
4. every proposal goes through guard -> verifiers -> policy like any other.
Identical proposals are not repeated within 6 hours.
"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
import time
import uuid

from .. import config, db
from ..i18n import t
from ..services import notify
from ..services import projects as prj
from ..services import situation
from ..services.people import SYSTEM_ACTOR
from . import agents, llm, proposals, rules
from .tools import ToolContext
from .trace import Trace

log = logging.getLogger("lacznik.autopilot")
_lock = threading.Lock()

KIND_TO_AGENT = {"fatigue_swap": "people", "fatigue_relieve": "people", "stock": "logistics", "expiry": "logistics",
                 "generator": "logistics", "task_unassigned": "operations", "site_full": "operations"}


def _signature(alerts: list[dict]) -> str:
    keys = sorted(f"{a['kind']}:{json.dumps(a['kw'], sort_keys=True, ensure_ascii=False, default=str)}"
                  for a in alerts if a["level"] in ("critical", "warning") and a["kind"] in KIND_TO_AGENT)
    return hashlib.sha256("|".join(keys).encode()).hexdigest()[:16]


def _alert_key(a: dict) -> str:
    stable = {k: v for k, v in a["kw"].items() if k not in ("hours", "score", "prio", "need", "days")}
    return a["kind"] + ":" + json.dumps(stable, sort_keys=True, ensure_ascii=False, default=str)


def notify_new_alerts(conn: sqlite3.Connection, alerts: list[dict]) -> int:
    sent = json.loads(db.get_setting(conn, "alerts_notified", "{}") or "{}")
    now = time.time()
    sent = {k: v for k, v in sent.items() if now - v < 2 * 3600}
    n = 0
    for a in alerts:
        if a["level"] != "critical":
            continue
        key = _alert_key(a)
        if key in sent:
            continue
        sent[key] = now
        for pid in notify.staff_ids(conn):
            lang = db.scalar(conn, "SELECT ui_lang FROM people WHERE id = ?", (pid,)) or "pl"
            text = situation.render(a, lang)
            notify.send_text(conn, [pid], t("n_alert", lang, text=text)[:200], text, level="critical", link=a["link"])
        n += 1
    with db.tx(conn):
        db.set_setting(conn, "alerts_notified", json.dumps(sent))
    return n


def cycle(conn: sqlite3.Connection, force: bool = False) -> dict:
    """One autopilot pass. Safe to call from any thread (serialised)."""
    if not _lock.acquire(blocking=False):
        return {"skipped": "another cycle is running"}
    try:
        project_id = prj.default_project_id(conn)
        if not project_id:
            return {"skipped": "no active project"}
        alerts = situation.alerts(conn, project_id)
        notified = notify_new_alerts(conn, alerts)
        sig = _signature(alerts)
        last_sig = db.get_setting(conn, "autopilot_sig", "")
        with db.tx(conn):
            db.set_setting(conn, "autopilot_last", db.ts())
            db.set_setting(conn, "autopilot_sig", sig)
        if sig == last_sig and not force:
            return {"skipped": "no change", "alerts": len(alerts), "notified": notified}
        suggestions = rules.plan(conn, project_id)
        fresh = [s for s in suggestions
                 if not proposals.recent_duplicate(conn, proposals._dedupe_key(s["tool"], s["args"]))]
        use_ai = db.get_setting(conn, "ai_mode", "auto") != "rules" and llm.available("planner")
        if use_ai and fresh:
            needed = sorted({KIND_TO_AGENT[a["kind"]] for a in alerts if a["kind"] in KIND_TO_AGENT})
            request = ("Autopilot cycle. Resolve the current problems with tools and proposals; do not repeat "
                       "anything already done.\nAlerts:\n" +
                       "\n".join(f"- [{a['level']}] {situation.render(a, 'en')}" for a in alerts[:15]) +
                       "\nRule-based suggestions (check them with tools; use them if they satisfy the constraints, "
                       "improve them if you find better options):\n" +
                       "\n".join(f"- {s['tool']} {json.dumps(s['args'], ensure_ascii=False)}" for s in fresh[:12]))
            try:
                res = agents.run(conn, request, SYSTEM_ACTOR, lang=config.DEFAULT_LANG, project_id=project_id,
                                 source="autopilot", agents=needed[:3] or None, max_steps=5)
                return {"mode": res["mode"], "proposals": len(res["proposals"]), "alerts": len(alerts),
                        "notified": notified}
            except Exception as e:  # never let a model problem stop the rules
                log.exception("autopilot AI run failed, falling back to rules: %s", e)
        run_id = "rules-" + uuid.uuid4().hex[:8]
        tr = None
        if fresh:
            tr = Trace(conn, run_id, source="rules", actor=SYSTEM_ACTOR, project_id=project_id,
                       request="Autopilot (rule planner, no models). Alerts: " +
                               "; ".join(situation.render(a, config.DEFAULT_LANG) for a in alerts[:15]))
            tr.step("mode", {"mode": "rules", "reason": "rule mode chosen in settings"
                             if db.get_setting(conn, "ai_mode", "auto") == "rules"
                             else llm.unavailable_reason("planner")})
        ctx = ToolContext(conn=conn, actor=SYSTEM_ACTOR, lang=config.DEFAULT_LANG, project_id=project_id,
                          run_id=run_id, source="rules", request_text="rule planner", trace=tr)
        made = [proposals.create(ctx, s["tool"], s["args"], s["rationale"], "rules") for s in fresh]
        settled = proposals.settle(ctx, made)
        if tr is not None:
            executed = sum(1 for p in settled if p["status"] == "executed")
            tr.finish(answer=f"Autopilot (reguły, bez modeli): {len(settled)} propozycji, wykonano {executed}.",
                      mode="rules", agents=["rules"], language=config.DEFAULT_LANG)
        return {"mode": "rules", "proposals": len(settled), "alerts": len(alerts), "notified": notified,
                "executed": sum(1 for p in settled if p["status"] == "executed")}
    finally:
        _lock.release()


class Loop(threading.Thread):
    """Background autopilot used by the web server."""

    def __init__(self, interval: int | None = None) -> None:
        super().__init__(daemon=True, name="autopilot")
        self.interval = interval or config.AUTOPILOT_INTERVAL_S
        self.stop_event = threading.Event()

    def run(self) -> None:
        self.stop_event.wait(15)  # let the server start first
        while not self.stop_event.is_set():
            try:
                conn = db.connect()
                if db.get_setting(conn, "autopilot", "on") == "on":
                    cycle(conn)
                    db.backup(conn, "auto") if _backup_due(conn) else None
                conn.close()
            except Exception:
                log.exception("autopilot cycle failed")
            self.stop_event.wait(self.interval)


def _backup_due(conn: sqlite3.Connection) -> bool:
    """Automatic versioned backup at most every 30 minutes."""
    last = db.get_setting(conn, "backup_last", "")
    if last and (db.utcnow() - db.parse_ts(last)).total_seconds() < 1800:
        return False
    with db.tx(conn):
        db.set_setting(conn, "backup_last", db.ts())
    return True
