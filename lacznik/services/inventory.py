"""Warehouses, stock lots (FEFO), transfers, reservations, expiry, consumption forecasts,
priority allocation and assets (generators with live fuel runtime).

Rules enforced here:
- Expired lots are never transferred or consumed (they can only be disposed).
- Picking is FEFO: first expiry, first out.
- Stock reserved for one site cannot be moved elsewhere unless that reservation is fulfilled.
- Forecast burn rate = max(modelled, measured), i.e. the more pessimistic one.
"""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta
from typing import Any

from .. import config, db, logbook
from ..i18n import t
from . import ServiceError
from .people import actor_lang, require_supervisor

EPS = 1e-9


def today() -> str:
    return db.utcnow().date().isoformat()


def items(conn: sqlite3.Connection) -> list[dict]:
    return db.rows(conn, "SELECT * FROM items ORDER BY priority_class, name")


def item(conn: sqlite3.Connection, item_id: int) -> dict:
    it = db.row(conn, "SELECT * FROM items WHERE id = ?", (item_id,))
    if not it:
        raise ServiceError("item not found")
    return it


def warehouses(conn: sqlite3.Connection) -> list[dict]:
    return db.rows(conn, "SELECT * FROM warehouses ORDER BY name")


def location_name(conn: sqlite3.Connection, kind: str, loc_id: int) -> str:
    table = "warehouses" if kind == "warehouse" else "sites"
    return db.scalar(conn, f"SELECT name FROM {table} WHERE id = ?", (loc_id,)) or f"{kind}#{loc_id}"


def _check_location(conn: sqlite3.Connection, kind: str, loc_id: int) -> None:
    if kind not in ("warehouse", "site"):
        raise ServiceError("bad location kind")
    table = "warehouses" if kind == "warehouse" else "sites"
    if not db.scalar(conn, f"SELECT id FROM {table} WHERE id = ?", (loc_id,)):
        raise ServiceError(f"{kind} {loc_id} not found")


# ---------------------------------------------------------------- quantities
def on_hand(conn: sqlite3.Connection, item_id: int, kind: str, loc_id: int, usable_only: bool = True) -> float:
    sql = "SELECT COALESCE(SUM(qty), 0) FROM stock_lots WHERE item_id = ? AND location_kind = ? AND location_id = ?"
    params: list[Any] = [item_id, kind, loc_id]
    if usable_only:
        sql += " AND (expires_on IS NULL OR expires_on >= ?)"
        params.append(today())
    return float(db.scalar(conn, sql, params) or 0)


def reserved(conn: sqlite3.Connection, item_id: int, warehouse_id: int, exclude_id: int | None = None) -> float:
    sql = "SELECT COALESCE(SUM(qty), 0) FROM reservations WHERE item_id = ? AND warehouse_id = ? AND status = 'active'"
    params: list[Any] = [item_id, warehouse_id]
    if exclude_id:
        sql += " AND id != ?"
        params.append(exclude_id)
    return float(db.scalar(conn, sql, params) or 0)


def available(conn: sqlite3.Connection, item_id: int, kind: str, loc_id: int,
              for_reservation_id: int | None = None) -> float:
    oh = on_hand(conn, item_id, kind, loc_id)
    if kind != "warehouse":
        return oh
    return oh - reserved(conn, item_id, loc_id, exclude_id=for_reservation_id)


def stock_summary(conn: sqlite3.Connection, kind: str, loc_id: int) -> list[dict]:
    out = []
    for it in items(conn):
        all_qty = on_hand(conn, it["id"], kind, loc_id, usable_only=False)
        if all_qty <= EPS and not (kind == "warehouse" and reserved(conn, it["id"], loc_id) > 0):
            continue
        usable = on_hand(conn, it["id"], kind, loc_id)
        res = reserved(conn, it["id"], loc_id) if kind == "warehouse" else 0.0
        nearest = db.scalar(conn, """SELECT MIN(expires_on) FROM stock_lots WHERE item_id = ? AND location_kind = ?
                                     AND location_id = ? AND qty > 0 AND expires_on >= ?""",
                            (it["id"], kind, loc_id, today()))
        out.append({**it, "on_hand": round(usable, 2), "expired": round(all_qty - usable, 2),
                    "reserved": round(res, 2), "available": round(usable - res, 2), "nearest_expiry": nearest})
    return out


def lots(conn: sqlite3.Connection, kind: str | None = None, loc_id: int | None = None,
         item_id: int | None = None) -> list[dict]:
    sql = "SELECT l.*, i.name AS item_name, i.unit FROM stock_lots l JOIN items i ON i.id = l.item_id WHERE l.qty > 0"
    params: list[Any] = []
    if kind:
        sql += " AND l.location_kind = ?"
        params.append(kind)
    if loc_id:
        sql += " AND l.location_id = ?"
        params.append(loc_id)
    if item_id:
        sql += " AND l.item_id = ?"
        params.append(item_id)
    out = db.rows(conn, sql + " ORDER BY i.name, l.expires_on IS NULL, l.expires_on", params)
    for lot in out:
        lot["location_name"] = location_name(conn, lot["location_kind"], lot["location_id"])
    return out


# ---------------------------------------------------------------- movements
def receive(conn: sqlite3.Connection, item_id: int, kind: str, loc_id: int, qty: float, actor: dict, *,
            expires_on: str | None = None, lot_code: str | None = None, project_id: int | None = None) -> int:
    require_supervisor(actor, actor_lang(actor))
    qty = float(qty)
    if qty <= 0:
        raise ServiceError(t("err_qty_positive", actor_lang(actor)))
    _check_location(conn, kind, loc_id)
    it = item(conn, item_id)
    with db.tx(conn):
        lot_id = db.insert(conn, "stock_lots", {"item_id": item_id, "location_kind": kind, "location_id": loc_id,
                                                "qty": qty, "expires_on": expires_on or None, "lot_code": lot_code})
        log_id = logbook.add(conn, "resource", t("log_received", "pl", qty=_fmt(qty), unit=it["unit"], item=it["name"],
                                                 loc=location_name(conn, kind, loc_id)),
                             project_id=project_id, actor_id=actor.get("id"), actor_label=actor.get("full_name"))
        db.insert(conn, "stock_moves", {"item_id": item_id, "lot_id": lot_id, "kind": "receive", "to_kind": kind,
                                        "to_id": loc_id, "qty": qty, "project_id": project_id,
                                        "actor_id": actor.get("id"), "log_id": log_id})
    return lot_id


def _take_fefo(conn: sqlite3.Connection, item_id: int, kind: str, loc_id: int, qty: float) -> list[tuple[dict, float]]:
    """Remove qty from non-expired lots, earliest expiry first. Caller holds the transaction."""
    remaining = qty
    taken: list[tuple[dict, float]] = []
    for lot in db.rows(conn, """SELECT * FROM stock_lots WHERE item_id = ? AND location_kind = ? AND location_id = ?
                                AND qty > 0 AND (expires_on IS NULL OR expires_on >= ?)
                                ORDER BY expires_on IS NULL, expires_on, id""", (item_id, kind, loc_id, today())):
        if remaining <= EPS:
            break
        take = min(lot["qty"], remaining)
        conn.execute("UPDATE stock_lots SET qty = ? WHERE id = ?", (round(lot["qty"] - take, 6), lot["id"]))
        taken.append((lot, take))
        remaining -= take
    if remaining > EPS:
        raise ServiceError(f"insufficient stock ({_fmt(qty - remaining)} of {_fmt(qty)})")
    return taken


def transfer(conn: sqlite3.Connection, item_id: int, qty: float, from_kind: str, from_id: int, to_kind: str,
             to_id: int, actor: dict, *, project_id: int | None = None, reservation_id: int | None = None) -> int:
    require_supervisor(actor, actor_lang(actor))
    lang = actor_lang(actor)
    qty = float(qty)
    if qty <= 0:
        raise ServiceError(t("err_qty_positive", lang))
    if (from_kind, from_id) == (to_kind, to_id):
        raise ServiceError(t("err_same_location", lang))
    _check_location(conn, from_kind, from_id)
    _check_location(conn, to_kind, to_id)
    it = item(conn, item_id)
    avail = available(conn, item_id, from_kind, from_id, for_reservation_id=reservation_id)
    if qty > avail + EPS:
        raise ServiceError(t("err_insufficient", lang, avail=_fmt(max(avail, 0)), unit=it["unit"], item=it["name"]))
    with db.tx(conn):
        taken = _take_fefo(conn, item_id, from_kind, from_id, qty)
        text = t("log_transfer", "pl", qty=_fmt(qty), unit=it["unit"], item=it["name"],
                 src=location_name(conn, from_kind, from_id), dst=location_name(conn, to_kind, to_id))
        log_id = logbook.add(conn, "resource", text, project_id=project_id, actor_id=actor.get("id"),
                             actor_label=actor.get("full_name"),
                             data={"item_id": item_id, "qty": qty, "from": [from_kind, from_id], "to": [to_kind, to_id]})
        for lot, take in taken:
            new_lot = db.insert(conn, "stock_lots", {"item_id": item_id, "location_kind": to_kind, "location_id": to_id,
                                                     "qty": take, "expires_on": lot["expires_on"],
                                                     "lot_code": lot["lot_code"]})
            db.insert(conn, "stock_moves", {"item_id": item_id, "lot_id": new_lot, "kind": "transfer",
                                            "from_kind": from_kind, "from_id": from_id, "to_kind": to_kind,
                                            "to_id": to_id, "qty": take, "project_id": project_id,
                                            "actor_id": actor.get("id"), "log_id": log_id})
    return log_id


def consume(conn: sqlite3.Connection, item_id: int, site_id: int, qty: float, actor: dict, note: str = "") -> int:
    lang = actor_lang(actor)
    qty = float(qty)
    if qty <= 0:
        raise ServiceError(t("err_qty_positive", lang))
    _check_location(conn, "site", site_id)
    it = item(conn, item_id)
    project_id = db.scalar(conn, "SELECT project_id FROM sites WHERE id = ?", (site_id,))
    with db.tx(conn):
        taken = _take_fefo(conn, item_id, "site", site_id, qty)
        log_id = logbook.add(conn, "resource", t("log_consumed", "pl", qty=_fmt(qty), unit=it["unit"], item=it["name"],
                                                 loc=location_name(conn, "site", site_id)) + (f" ({note})" if note else ""),
                             project_id=project_id, actor_id=actor.get("id"), actor_label=actor.get("full_name"))
        for lot, take in taken:
            db.insert(conn, "stock_moves", {"item_id": item_id, "lot_id": lot["id"], "kind": "consume",
                                            "from_kind": "site", "from_id": site_id, "qty": take,
                                            "project_id": project_id, "actor_id": actor.get("id"), "log_id": log_id})
    return log_id


def dispose_lot(conn: sqlite3.Connection, lot_id: int, actor: dict, reason: str = "expired") -> int:
    require_supervisor(actor, actor_lang(actor))
    lot = db.row(conn, "SELECT * FROM stock_lots WHERE id = ?", (lot_id,))
    if not lot or lot["qty"] <= 0:
        raise ServiceError("lot not found")
    it = item(conn, lot["item_id"])
    with db.tx(conn):
        conn.execute("UPDATE stock_lots SET qty = 0 WHERE id = ?", (lot_id,))
        log_id = logbook.add(conn, "resource", t("log_disposed", "pl", qty=_fmt(lot["qty"]), unit=it["unit"],
                                                 item=it["name"], loc=location_name(conn, lot["location_kind"],
                                                                                   lot["location_id"]), reason=reason),
                             actor_id=actor.get("id"), actor_label=actor.get("full_name"))
        db.insert(conn, "stock_moves", {"item_id": lot["item_id"], "lot_id": lot_id, "kind": "dispose",
                                        "from_kind": lot["location_kind"], "from_id": lot["location_id"],
                                        "qty": lot["qty"], "actor_id": actor.get("id"), "log_id": log_id})
    return log_id


# ---------------------------------------------------------------- reservations
def reservations(conn: sqlite3.Connection, status: str | None = "active", project_id: int | None = None) -> list[dict]:
    sql = """SELECT r.*, i.name AS item_name, i.unit, w.name AS warehouse_name, s.name AS site_name,
             s.vulnerable AS site_vulnerable, s.occupancy AS site_occupancy
             FROM reservations r JOIN items i ON i.id = r.item_id JOIN warehouses w ON w.id = r.warehouse_id
             LEFT JOIN sites s ON s.id = r.site_id WHERE 1=1"""
    params: list[Any] = []
    if status:
        sql += " AND r.status = ?"
        params.append(status)
    if project_id:
        sql += " AND r.project_id = ?"
        params.append(project_id)
    return db.rows(conn, sql + " ORDER BY r.priority DESC, r.needed_by IS NULL, r.needed_by, r.id", params)


def create_reservation(conn: sqlite3.Connection, item_id: int, qty: float, warehouse_id: int, actor: dict, *,
                       site_id: int | None = None, project_id: int | None = None, priority: int = 3,
                       needed_by: str | None = None, by: str | None = None) -> int:
    require_supervisor(actor, actor_lang(actor))
    lang = actor_lang(actor)
    qty = float(qty)
    if qty <= 0:
        raise ServiceError(t("err_qty_positive", lang))
    _check_location(conn, "warehouse", warehouse_id)
    if site_id:
        _check_location(conn, "site", site_id)
        project_id = project_id or db.scalar(conn, "SELECT project_id FROM sites WHERE id = ?", (site_id,))
    it = item(conn, item_id)
    avail = available(conn, item_id, "warehouse", warehouse_id)
    if qty > avail + EPS:
        raise ServiceError(t("err_insufficient", lang, avail=_fmt(max(avail, 0)), unit=it["unit"], item=it["name"]))
    priority = max(1, min(5, int(priority)))
    with db.tx(conn):
        rid = db.insert(conn, "reservations", {"item_id": item_id, "qty": qty, "warehouse_id": warehouse_id,
                                               "site_id": site_id, "project_id": project_id, "priority": priority,
                                               "needed_by": needed_by, "created_by": by or str(actor.get("id"))})
        logbook.add(conn, "resource", t("log_reserved", "pl", qty=_fmt(qty), unit=it["unit"], item=it["name"],
                                        src=location_name(conn, "warehouse", warehouse_id),
                                        dst=location_name(conn, "site", site_id) if site_id else "-", prio=priority),
                    project_id=project_id, actor_id=actor.get("id"), actor_label=actor.get("full_name"))
    return rid


def fulfill_reservation(conn: sqlite3.Connection, reservation_id: int, actor: dict) -> int:
    require_supervisor(actor, actor_lang(actor))
    r = db.row(conn, "SELECT * FROM reservations WHERE id = ?", (reservation_id,))
    if not r or r["status"] != "active":
        raise ServiceError(t("err_reservation_closed", actor_lang(actor)))
    if not r["site_id"]:
        raise ServiceError("reservation has no destination site")
    with db.tx(conn):
        log_id = transfer(conn, r["item_id"], r["qty"], "warehouse", r["warehouse_id"], "site", r["site_id"], actor,
                          project_id=r["project_id"], reservation_id=reservation_id)
        conn.execute("UPDATE reservations SET status = 'fulfilled' WHERE id = ?", (reservation_id,))
    return log_id


def cancel_reservation(conn: sqlite3.Connection, reservation_id: int, actor: dict) -> None:
    require_supervisor(actor, actor_lang(actor))
    with db.tx(conn):
        conn.execute("UPDATE reservations SET status = 'cancelled' WHERE id = ? AND status = 'active'",
                     (reservation_id,))


def allocation_plan(conn: sqlite3.Connection, item_id: int, warehouse_id: int) -> dict:
    """If stock cannot cover every active reservation, who gets it first?
    Order: reservation priority (5 first), then share of vulnerable people at the site, then deadline."""
    it = item(conn, item_id)
    stock = on_hand(conn, item_id, "warehouse", warehouse_id)
    res = [r for r in reservations(conn) if r["item_id"] == item_id and r["warehouse_id"] == warehouse_id]

    def key(r: dict) -> tuple:
        share = (r["site_vulnerable"] or 0) / max(1, r["site_occupancy"] or 0)
        return (-r["priority"], -share, r["needed_by"] or "9999")

    left = stock
    plan = []
    for r in sorted(res, key=key):
        give = max(0.0, min(r["qty"], left))
        left -= give
        plan.append({**r, "covered": round(give, 2), "short": round(r["qty"] - give, 2)})
    return {"item": it, "stock": round(stock, 2), "requested": round(sum(r["qty"] for r in res), 2),
            "plan": plan, "left": round(left, 2)}


# ---------------------------------------------------------------- forecasts
def _measured_rate(conn: sqlite3.Connection, item_id: int, site_id: int, now: datetime) -> float:
    since = now - timedelta(hours=24)
    r = db.row(conn, """SELECT COALESCE(SUM(qty), 0) AS total, MIN(ts) AS first FROM stock_moves
                        WHERE kind = 'consume' AND item_id = ? AND from_kind = 'site' AND from_id = ? AND ts > ?""",
               (item_id, site_id, db.ts(since)))
    if not r or not r["total"]:
        return 0.0
    span_h = max(6.0, (now - db.parse_ts(r["first"])).total_seconds() / 3600)
    return float(r["total"]) / span_h


def forecast_site(conn: sqlite3.Connection, site_id: int, now: datetime | None = None) -> list[dict]:
    now = now or db.utcnow()
    site = db.row(conn, "SELECT * FROM sites WHERE id = ?", (site_id,))
    if not site:
        raise ServiceError("site not found")
    out = []
    for it in items(conn):
        if it["per_person_day"] is None:
            continue
        people = site["vulnerable"] if it["vulnerable_only"] else site["occupancy"]
        modelled = it["per_person_day"] * people / 24
        measured = _measured_rate(conn, it["id"], site_id, now)
        rate = max(modelled, measured)
        oh = on_hand(conn, it["id"], "site", site_id)
        incoming = float(db.scalar(conn, """SELECT COALESCE(SUM(qty), 0) FROM reservations WHERE item_id = ?
                                            AND site_id = ? AND status = 'active'""", (it["id"], site_id)) or 0)
        hours = (oh / rate) if rate > EPS else None
        if hours is None:
            status = "ok"
        elif hours < config.STOCK_CRITICAL_H:
            status = "critical"
        elif hours < config.STOCK_LOW_H:
            status = "low"
        else:
            status = "ok"
        out.append({"item_id": it["id"], "item": it["name"], "unit": it["unit"], "priority_class": it["priority_class"],
                    "on_hand": round(oh, 1), "incoming": round(incoming, 1), "rate_per_h": round(rate, 2),
                    "modelled_per_h": round(modelled, 2), "measured_per_h": round(measured, 2),
                    "hours_left": round(hours, 1) if hours is not None else None, "status": status,
                    "people_basis": people,
                    "need_for_24h": round(max(0.0, rate * 24 - oh - incoming), 1)})
    out.sort(key=lambda f: (f["hours_left"] if f["hours_left"] is not None else 1e9))
    return out


def expiring(conn: sqlite3.Connection, days: int | None = None) -> list[dict]:
    days = config.EXPIRY_WARN_DAYS if days is None else days
    limit = (db.utcnow().date() + timedelta(days=days)).isoformat()
    out = db.rows(conn, """SELECT l.*, i.name AS item_name, i.unit FROM stock_lots l JOIN items i ON i.id = l.item_id
                           WHERE l.qty > 0 AND l.expires_on IS NOT NULL AND l.expires_on <= ?
                           ORDER BY l.expires_on""", (limit,))
    t0 = db.utcnow().date()
    for lot in out:
        lot["location_name"] = location_name(conn, lot["location_kind"], lot["location_id"])
        lot["days_left"] = (date.fromisoformat(lot["expires_on"]) - t0).days
        lot["expired"] = lot["days_left"] < 0
    return out


# ---------------------------------------------------------------- assets
def fuel_now(asset: dict, now: datetime | None = None) -> float | None:
    if asset.get("fuel_level_l") is None:
        return None
    level = float(asset["fuel_level_l"])
    if asset.get("status") == "in_use" and asset.get("fuel_rate_lph") and asset.get("fuel_at"):
        hours = ((now or db.utcnow()) - db.parse_ts(asset["fuel_at"])).total_seconds() / 3600
        level -= float(asset["fuel_rate_lph"]) * max(0.0, hours)
    return round(max(0.0, level), 1)


def assets(conn: sqlite3.Connection, project_id: int | None = None) -> list[dict]:
    sql = "SELECT a.*, tm.name AS team_name FROM assets a LEFT JOIN teams tm ON tm.id = a.team_id"
    params: list[Any] = []
    if project_id:
        sql += " WHERE a.project_id = ? OR a.project_id IS NULL"
        params.append(project_id)
    out = db.rows(conn, sql + " ORDER BY a.kind, a.name", params)
    now = db.utcnow()
    for a in out:
        a["location_name"] = location_name(conn, a["location_kind"], a["location_id"]) if a["location_kind"] else "-"
        a["fuel_now"] = fuel_now(a, now)
        a["runtime_h"] = (round(a["fuel_now"] / a["fuel_rate_lph"], 1)
                          if a["fuel_now"] is not None and a.get("fuel_rate_lph") else None)
        a["low"] = a["runtime_h"] is not None and a["status"] == "in_use" and a["runtime_h"] < config.GENERATOR_LOW_H
    return out


def move_asset(conn: sqlite3.Connection, asset_id: int, kind: str, loc_id: int, actor: dict, *,
               status: str | None = None, project_id: int | None = None, team_id: int | None = None) -> int:
    require_supervisor(actor, actor_lang(actor))
    _check_location(conn, kind, loc_id)
    a = db.row(conn, "SELECT * FROM assets WHERE id = ?", (asset_id,))
    if not a:
        raise ServiceError("asset not found")
    values: dict[str, Any] = {"location_kind": kind, "location_id": loc_id}
    if project_id is not None:
        values["project_id"] = project_id
    if team_id is not None:
        values["team_id"] = team_id
    if status:
        values["status"] = status
        if a["fuel_level_l"] is not None:  # freeze/restart the fuel clock at the current level
            values["fuel_level_l"] = fuel_now(a)
            values["fuel_at"] = db.ts()
    with db.tx(conn):
        db.update(conn, "assets", asset_id, values)
        log_id = logbook.add(conn, "resource", t("log_asset_moved", "pl", asset=a["name"],
                                                 loc=location_name(conn, kind, loc_id), status=status or a["status"]),
                             project_id=project_id or a["project_id"], actor_id=actor.get("id"),
                             actor_label=actor.get("full_name"))
    return log_id


def refuel(conn: sqlite3.Connection, asset_id: int, liters: float, from_kind: str, from_id: int, actor: dict) -> int:
    """Take fuel (an item of category 'fuel') from a location and put it in the asset's tank."""
    require_supervisor(actor, actor_lang(actor))
    lang = actor_lang(actor)
    a = db.row(conn, "SELECT * FROM assets WHERE id = ?", (asset_id,))
    if not a or a["fuel_capacity_l"] is None:
        raise ServiceError("asset has no fuel tank")
    liters = float(liters)
    if liters <= 0:
        raise ServiceError(t("err_qty_positive", lang))
    current = fuel_now(a) or 0.0
    if current + liters > a["fuel_capacity_l"] + EPS:
        raise ServiceError(t("err_tank_overflow", lang, room=_fmt(a["fuel_capacity_l"] - current)))
    fuel_item = db.row(conn, "SELECT * FROM items WHERE category = 'fuel' ORDER BY id LIMIT 1")
    if not fuel_item:
        raise ServiceError("no fuel item defined")
    if liters > available(conn, fuel_item["id"], from_kind, from_id) + EPS:
        raise ServiceError(t("err_insufficient", lang, avail=_fmt(available(conn, fuel_item["id"], from_kind, from_id)),
                             unit=fuel_item["unit"], item=fuel_item["name"]))
    with db.tx(conn):
        taken = _take_fefo(conn, fuel_item["id"], from_kind, from_id, liters)
        db.update(conn, "assets", asset_id, {"fuel_level_l": round(current + liters, 2), "fuel_at": db.ts()})
        log_id = logbook.add(conn, "resource", t("log_refuel", "pl", asset=a["name"], qty=_fmt(liters),
                                                 src=location_name(conn, from_kind, from_id)),
                             project_id=a["project_id"], actor_id=actor.get("id"), actor_label=actor.get("full_name"))
        for lot, take in taken:
            db.insert(conn, "stock_moves", {"item_id": fuel_item["id"], "lot_id": lot["id"], "kind": "refuel",
                                            "from_kind": from_kind, "from_id": from_id, "qty": take,
                                            "project_id": a["project_id"], "actor_id": actor.get("id"),
                                            "log_id": log_id})
    return log_id


def _fmt(x: float) -> str:
    return f"{x:.0f}" if abs(x - round(x)) < 1e-6 else f"{x:.1f}"
