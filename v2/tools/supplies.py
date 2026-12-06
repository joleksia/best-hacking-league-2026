"""Stock, places, items and assets."""
from __future__ import annotations

import sqlite3

from .base import ToolError, log, must, require_supervisor, row, rows, tool
from .people import _fold

ASSET_KINDS = ("vehicle", "generator", "pump", "other")


def _find(conn: sqlite3.Connection, table: str, name: str) -> dict | None:
    want = _fold(name)
    exact = [r for r in rows(conn, f"SELECT * FROM {table}") if _fold(r["name"]) == want]
    if exact:
        return exact[0]
    near = [r for r in rows(conn, f"SELECT * FROM {table}") if want and want in _fold(r["name"])]
    if len(near) > 1:
        raise ToolError(f"'{name}' matches several: {', '.join(r['name'] for r in near)}. Which one?")
    return near[0] if near else None


@tool("place_get_or_create", risk="low")
def place_get_or_create(conn: sqlite3.Connection, actor: dict | None, name: str, kind: str = "warehouse",
                        incident_id: int | None = None) -> dict:
    """Find a place (warehouse, shelter, point) by name, or create it.

    Recipe: change_stock, transfer_stock, asset changes.
    Needs: supervisor to create; a name.
    Does: returns the place; a new place goes on the completion list for its location.
    Logs: "Place created: <name>" (only when created).
    """
    found = _find(conn, "places", name)
    if found:
        return {"place_id": found["id"], "created": False, "name": found["name"]}
    require_supervisor(actor)
    if not (name or "").strip():
        raise ToolError("A place needs a name.")
    pid = conn.execute("INSERT INTO places(name, kind, incident_id) VALUES (?, ?, ?)",
                       (name.strip(), kind, incident_id)).lastrowid
    conn.execute("INSERT OR IGNORE INTO missing_info(incident_id, subject, field) VALUES (?, ?, 'location')",
                 (incident_id, f"place:{pid}"))
    log(conn, actor, "place_create", f"Place created: {name.strip()}", incident_id=incident_id,
        data={"place_id": pid})
    return {"place_id": pid, "created": True, "name": name.strip()}


@tool("item_get_or_create", risk="low")
def item_get_or_create(conn: sqlite3.Connection, actor: dict | None, name: str, unit: str | None = None,
                       incident_id: int | None = None) -> dict:
    """Find an item by name, or create it.

    Recipe: change_stock, transfer_stock.
    Needs: supervisor to create; a name.
    Does: returns the item; a new item without a unit or minimum level goes on the completion list.
    Logs: "Item created: <name>" (only when created).
    """
    found = _find(conn, "items", name)
    if found:
        return {"item_id": found["id"], "created": False, "name": found["name"]}
    require_supervisor(actor)
    if not (name or "").strip():
        raise ToolError("An item needs a name.")
    iid = conn.execute("INSERT INTO items(name, unit) VALUES (?, ?)", (name.strip(), unit or "pcs")).lastrowid
    fields = ["minimum level"] + ([] if unit else ["unit"])
    conn.executemany("INSERT OR IGNORE INTO missing_info(incident_id, subject, field) VALUES (?, ?, ?)",
                     [(incident_id, f"item:{iid}", f) for f in fields])
    log(conn, actor, "item_create", f"Item created: {name.strip()}", incident_id=incident_id, data={"item_id": iid})
    return {"item_id": iid, "created": True, "name": name.strip()}


@tool("stock_adjust", risk="low")
def stock_adjust(conn: sqlite3.Connection, actor: dict | None, item_id: int, place_id: int, delta: float,
                 reason: str = "", incident_id: int | None = None) -> dict:
    """Add (delta > 0) or remove (delta < 0) stock of an item at a place.

    Recipe: change_stock, transfer_stock.
    Needs: supervisor; delta not 0; removing no more than there is.
    Does: changes the quantity; reports below_minimum when the new quantity is under the item's minimum level.
    Logs: "Stock <item> at <place>: +/-<delta> -> <qty> [reason]".
    """
    require_supervisor(actor)
    item = must(conn, "items", item_id, "Item")
    place = must(conn, "places", place_id, "Place")
    delta = float(delta)
    if delta == 0:
        raise ToolError("The change is 0.")
    cur = row(conn, "SELECT qty FROM stock WHERE item_id = ? AND place_id = ?", (item_id, place_id))
    have = cur["qty"] if cur else 0.0
    if have + delta < 0:
        raise ToolError(f"{place['name']} has only {have:g} {item['unit']} of {item['name']}.")
    conn.execute("INSERT INTO stock VALUES (?, ?, ?) ON CONFLICT(item_id, place_id) DO UPDATE SET qty = ?",
                 (item_id, place_id, have + delta, have + delta))
    qty = have + delta
    log(conn, actor, "stock_adjust", f"Stock {item['name']} at {place['name']}: {delta:+g} -> {qty:g}"
        + (f" ({reason})" if reason else ""), incident_id=incident_id or place["incident_id"],
        data={"item_id": item_id, "place_id": place_id, "delta": delta, "qty": qty})
    return {"qty": qty, "below_minimum": qty < item["min_level"], "min_level": item["min_level"],
            "share_of_stock": abs(delta) / have if have else 1.0}


@tool("asset_upsert", risk="low")
def asset_upsert(conn: sqlite3.Connection, actor: dict | None, name: str, kind: str = "other",
                 place_id: int | None = None, status: str | None = None, note: str | None = None) -> dict:
    """Add an asset or change its place, status (ok, in use, broken) or note (e.g. fuel level).

    Recipe: asset changes.
    Needs: supervisor; kind vehicle, generator, pump or other for a new asset.
    Does: creates or updates the asset; only the given fields change.
    Logs: "Asset <name>: <what changed>".
    """
    require_supervisor(actor)
    a = _find(conn, "assets", name)
    if a is None:
        if kind not in ASSET_KINDS:
            raise ToolError(f"Asset kind must be one of: {', '.join(ASSET_KINDS)}.")
        aid = conn.execute("INSERT INTO assets(name, kind, place_id, status, note) VALUES (?, ?, ?, ?, ?)",
                           (name.strip(), kind, place_id, status or "ok", note)).lastrowid
        log(conn, actor, "asset_upsert", f"Asset added: {name.strip()} ({kind})", data={"asset_id": aid})
        return {"asset_id": aid, "created": True}
    changes = {k: v for k, v in (("place_id", place_id), ("status", status), ("note", note)) if v is not None}
    if not changes:
        raise ToolError(f"Nothing to change for {a['name']}.")
    conn.execute(f"UPDATE assets SET {', '.join(f'{k} = ?' for k in changes)} WHERE id = ?",
                 (*changes.values(), a["id"]))
    log(conn, actor, "asset_upsert", f"Asset {a['name']}: " + ", ".join(f"{k}={v}" for k, v in changes.items()),
        data={"asset_id": a["id"], **changes})
    return {"asset_id": a["id"], "created": False}


@tool("asset_remove", risk="medium")
def asset_remove(conn: sqlite3.Connection, actor: dict | None, name: str, reason: str = "") -> dict:
    """Remove an asset that is gone (written off, returned).

    Recipe: asset changes.
    Needs: supervisor; the asset exists.
    Does: deletes the asset row (the log keeps its history).
    Logs: "Asset removed: <name> [reason]".
    """
    require_supervisor(actor)
    a = _find(conn, "assets", name)
    if a is None:
        raise ToolError(f"No asset called {name}.")
    conn.execute("DELETE FROM assets WHERE id = ?", (a["id"],))
    log(conn, actor, "asset_remove", f"Asset removed: {a['name']}" + (f" ({reason})" if reason else ""),
        data={"asset": a})
    return {"asset_id": a["id"]}
