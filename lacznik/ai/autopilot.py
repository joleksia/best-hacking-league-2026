"""Autopilot: watches the situation and acts within the autonomy policy.

Every cycle (default 5 min, or on demand):
1. compute alerts (fatigue, supplies, expiry, generators, urgent tasks, full sites);
2. notify staff about new critical alerts (once per alert per 2 h);
3. if alerts or staffing changed: the decision models (rules.plan: the staffing decision tree,
   optimal shift filling, supply forecast, urgent tasks) propose the fixes. No language model
   is needed: the autopilot works the same with the Wi-Fi off;
4. every proposal goes through guard -> verifier (a second opinion, when one is reachable) ->
   policy like any other.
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
from datetime import timedelta

from .. import config, db
from ..i18n import t
from ..services import notify
from ..services import projects as prj
from ..services import situation
from ..services.people import SYSTEM_ACTOR
from . import llm, proposals, rules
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


def notify_new_alerts(conn: sqlite3.Connection, alerts: list[dict], project_id: int | None = None) -> int:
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
        for pid in notify.supervisor_ids(conn, project_id):
            lang = db.scalar(conn, "SELECT ui_lang FROM people WHERE id = ?", (pid,)) or "pl"
            text = situation.render(a, lang)
            notify.send_text(conn, [pid], t("n_alert", lang, text=text)[:200], text, level="critical", link=a["link"])
        n += 1
    with db.tx(conn):
        db.set_setting(conn, "alerts_notified", json.dumps(sent))
    return n


def cycle(conn: sqlite3.Connection, force: bool = False) -> dict:
    """One autopilot pass over every active project (incident). Safe to call from any thread (serialised)."""
    if not _lock.acquire(blocking=False):
        return {"skipped": "another cycle is running"}
    try:
        llm.sync_cloud_switch(conn)
        pids = [p["id"] for p in prj.projects(conn, "active")]
        with db.tx(conn):
            db.set_setting(conn, "autopilot_last", db.ts())
        if not pids:
            return {"skipped": "no active project"}
        total: dict = {"mode": "rules", "proposals": 0, "alerts": 0, "notified": 0, "executed": 0, "projects": len(pids)}
        skipped = 0
        for pid in pids:
            r = _cycle_project(conn, pid, force)
            for k in ("proposals", "alerts", "notified", "executed"):
                total[k] += r.get(k, 0) or 0
            skipped += "skipped" in r
        if skipped == len(pids):
            total["skipped"] = "no change"
        return total
    finally:
        _lock.release()


def _cycle_project(conn: sqlite3.Connection, project_id: int, force: bool) -> dict:
    if True:  # keeps the indentation of the original single-project body
        alerts = situation.alerts(conn, project_id)
        notified = notify_new_alerts(conn, alerts, project_id)
        sig = _signature(alerts) + ":" + _shift_signature(conn, project_id)
        last_sig = db.get_setting(conn, f"autopilot_sig:{project_id}", "")
        with db.tx(conn):
            db.set_setting(conn, f"autopilot_sig:{project_id}", sig)
        if sig == last_sig and not force:
            return {"skipped": "no change", "alerts": len(alerts), "notified": notified}
        suggestions = rules.plan(conn, project_id)
        fresh = [s for s in suggestions
                 if not proposals.recent_duplicate(conn, proposals._dedupe_key(s["tool"], s["args"]))]
        run_id = "rules-" + uuid.uuid4().hex[:8]
        tr = None
        if fresh:
            tr = Trace(conn, run_id, source="rules", actor=SYSTEM_ACTOR, project_id=project_id,
                       request="Autopilot (decision models). Alerts: " +
                               "; ".join(situation.render(a, config.DEFAULT_LANG) for a in alerts[:15]))
            tr.step("mode", {"mode": "rules", "reason": "the autopilot decides with decision models, not a language "
                                                        "model; the verifier gives a second opinion when reachable"})
        ctx = ToolContext(conn=conn, actor=SYSTEM_ACTOR, lang=config.DEFAULT_LANG, project_id=project_id,
                          run_id=run_id, source="rules", request_text="rule planner", trace=tr)
        made = [proposals.create(ctx, s["tool"], s["args"], s["rationale"], "rules") for s in fresh]
        drafts = [p for p in made if p["status"] == "draft"]
        if drafts and db.get_setting(conn, "ai_mode", "auto") != "rules" and llm.available("verifier_1"):
            ctx.request_text = "Autopilot cycle. Problems: " + "; ".join(situation.render(a, "en") for a in alerts[:15])
            proposals.verify_all(ctx, drafts)
        settled = proposals.settle(ctx, made)
        if tr is not None:
            executed = sum(1 for p in settled if p["status"] == "executed")
            tr.finish(answer=f"Autopilot (modele decyzyjne): {len(settled)} propozycji, wykonano {executed}.",
                      mode="rules", agents=["rules"], language=config.DEFAULT_LANG)
        return {"mode": "rules", "proposals": len(settled), "alerts": len(alerts), "notified": notified,
                "executed": sum(1 for p in settled if p["status"] == "executed")}


def _shift_signature(conn: sqlite3.Connection, project_id: int) -> str:
    """Staffing state of shifts the autopilot looks after, so a short shift triggers a new pass."""
    now = db.utcnow()
    rows = db.rows(conn, """SELECT s.id, s.headcount, (SELECT COUNT(*) FROM shift_assignments a WHERE a.shift_id = s.id
                            AND a.status = 'assigned') AS n FROM shifts s WHERE s.project_id = ? AND s.ends_at > ?
                            AND s.starts_at < ? ORDER BY s.id""",
                   (project_id, db.ts(now), db.ts(now + timedelta(hours=config.SHIFT_LOOKAHEAD_H))))
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()[:12]


class Loop(threading.Thread):
    """Background autopilot used by the web server."""

    def __init__(self, interval: int | None = None) -> None:
        super().__init__(daemon=True, name="autopilot")
        self.interval = interval or config.AUTOPILOT_INTERVAL_S
        self.stop_event = threading.Event()

    def run(self) -> None:
        self.stop_event.wait(15)  # let the server start first
        while not self.stop_event.is_set():
            conn = None
            try:
                conn = db.connect()
                if db.get_setting(conn, "autopilot", "on") == "on":
                    cycle(conn)
                    db.backup(conn, "auto") if _backup_due(conn) else None
            except Exception:
                log.exception("autopilot cycle failed")
            finally:
                if conn is not None:
                    conn.close()
            self.stop_event.wait(self.interval)


def _backup_due(conn: sqlite3.Connection) -> bool:
    """Automatic versioned backup at most every 30 minutes."""
    last = db.get_setting(conn, "backup_last", "")
    if last and (db.utcnow() - db.parse_ts(last)).total_seconds() < 1800:
        return False
    with db.tx(conn):
        db.set_setting(conn, "backup_last", db.ts())
    return True
