"""Official refuge points from PSP ("Punkty schronienia w Polsce", KG PSP, CC BY 4.0).

Sources, in order of preference:
1. Official CSV from https://gdziesieukryc.pl/PS_XML/punkty_schronienia.csv (11 columns,
   UTF-8 with BOM), downloaded by `python -m lacznik shelters fetch` while online.
2. Bundled offline snapshot data/shelters/psp_snapshot.csv.gz (PSP data as of 2026-10-24,
   87,806 points; voivodeship derived approximately from coordinates).

PSP data has location, address and availability only: no capacity, no protection level.
Capacity and occupancy come from our own site records.
"""
from __future__ import annotations

import csv
import gzip
import io
import math
import sqlite3
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from .. import config, db, logbook

OFFICIAL_COLUMNS = {
    "id": "Identyfikator publiczny", "gmina": "Gmina", "powiat": "Powiat", "voivodeship": "Wojewodztwo",
    "lat": "Szerokosc geograficzna", "lon": "Dlugosc geograficzna", "address": "Adres", "availability": "Dostepnosc",
}
AVAILABILITY = ("Całodobowa", "Określone godziny", "Na żądanie")


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return raw.decode("utf-8-sig")


def parse(text: str, default_source: str) -> tuple[list[tuple], str]:
    """Parse the official CSV or our snapshot. Raises ValueError on an unknown format."""
    source = default_source
    lines = text.splitlines()
    if lines and lines[0].startswith("# source_date="):
        source = "snapshot:" + lines[0].split("=", 1)[1].strip()
        lines = lines[1:]
    reader = csv.reader(io.StringIO("\n".join(lines)))
    header = next(reader)
    out: list[tuple] = []
    if OFFICIAL_COLUMNS["id"] in header:
        idx = {k: header.index(v) for k, v in OFFICIAL_COLUMNS.items() if v in header}
        missing = [v for k, v in OFFICIAL_COLUMNS.items() if k not in idx]
        if missing:
            raise ValueError(f"PSP CSV is missing columns: {missing}")
        for r in reader:
            if not r or not r[idx["id"]].strip():
                continue
            out.append((r[idx["id"]].strip(), float(r[idx["lat"]]), float(r[idx["lon"]]), r[idx["address"]].strip(),
                        r[idx["gmina"]].strip(), r[idx["powiat"]].strip(), r[idx["voivodeship"]].strip().lower(),
                        r[idx["availability"]].strip(), source))
    elif header[:3] == ["id", "lat", "lon"]:
        for r in reader:
            if not r:
                continue
            rid, lat, lon, address, gmina, voiv, avail = r[:7]
            out.append((rid, float(lat), float(lon), address, gmina, "", voiv, avail, source))
    else:
        raise ValueError(f"unknown shelter file header: {header[:4]}")
    return out, source


def import_file(conn: sqlite3.Connection, path: Path, default_source: str = "official-csv") -> dict:
    records, source = parse(_read_text(path), default_source)
    if len(records) < 1000:
        raise ValueError(f"only {len(records)} records, refusing to replace the shelter table")
    with db.tx(conn):
        conn.execute("DELETE FROM shelters WHERE id NOT IN (SELECT shelter_id FROM sites WHERE shelter_id IS NOT NULL)")
        conn.executemany("""INSERT OR REPLACE INTO shelters(id, lat, lon, address, gmina, powiat, voivodeship,
                            availability, source) VALUES (?,?,?,?,?,?,?,?,?)""", records)
        db.set_setting(conn, "shelters_source", source)
        db.set_setting(conn, "shelters_count", str(len(records)))
        logbook.add(conn, "system", f"Zaimportowano {len(records)} punktów schronienia PSP ({source}).")
    return {"count": len(records), "source": source}


def ensure_loaded(conn: sqlite3.Connection) -> None:
    if not db.scalar(conn, "SELECT 1 FROM shelters LIMIT 1") and config.SHELTER_SNAPSHOT.exists():
        import_file(conn, config.SHELTER_SNAPSHOT, "snapshot")


def fetch_official(conn: sqlite3.Connection, timeout: float = 120) -> dict:
    """Download the official CSV (needs Internet) and import it."""
    import httpx

    target = config.DATA_DIR / "shelters" / "punkty_schronienia.csv"
    target.parent.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        resp = client.get(config.SHELTER_CSV_URL, headers={"User-Agent": "lacznik/0.1 (crisis-coordination demo)"})
        resp.raise_for_status()
    target.write_bytes(resp.content)
    date = "unknown"
    if resp.headers.get("last-modified"):
        date = parsedate_to_datetime(resp.headers["last-modified"]).date().isoformat()
    return import_file(conn, target, f"official-csv:{date}")


def info(conn: sqlite3.Connection) -> dict:
    return {"count": int(db.scalar(conn, "SELECT COUNT(*) FROM shelters") or 0),
            "source": db.get_setting(conn, "shelters_source", "-")}


def get(conn: sqlite3.Connection, shelter_id: str) -> dict | None:
    sh = db.row(conn, "SELECT * FROM shelters WHERE id = ?", (shelter_id,))
    if sh:
        sh["sites"] = db.rows(conn, """SELECT s.id, s.name, s.status, s.occupancy, s.capacity, p.name AS project_name
                                       FROM sites s JOIN projects p ON p.id = s.project_id WHERE s.shelter_id = ?""",
                              (shelter_id,))
    return sh


def km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _filters(availability: str | None, query: str | None, voivodeship: str | None) -> tuple[str, list[Any]]:
    sql, params = "", []
    if availability:
        sql += " AND availability = ?"
        params.append(availability)
    if voivodeship:
        sql += " AND voivodeship = ?"
        params.append(voivodeship.lower())
    if query:
        sql += " AND (address LIKE ? OR gmina LIKE ? OR id = ?)"
        params += [f"%{query}%", f"%{query}%", query.strip().upper()]
    return sql, params


def query_bbox(conn: sqlite3.Connection, south: float, west: float, north: float, east: float, zoom: int,
               availability: str | None = None, query: str | None = None, voivodeship: str | None = None,
               max_points: int = 2500) -> dict:
    """Points inside the map view, or grid clusters when there are too many to draw."""
    fsql, fparams = _filters(availability, query, voivodeship)
    base = " FROM shelters WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?" + fsql
    params = [south, north, west, east, *fparams]
    total = int(db.scalar(conn, "SELECT COUNT(*)" + base, params) or 0)
    if total <= max_points or zoom >= 14:
        limit = max_points if zoom < 14 else 8000
        pts = db.rows(conn, "SELECT id, lat, lon, address, gmina, availability" + base + " LIMIT ?",
                      [*params, limit])
        active = {r["shelter_id"] for r in db.rows(conn, "SELECT shelter_id FROM sites WHERE shelter_id IS NOT NULL "
                                                          "AND status != 'closed'")}
        for p in pts:
            p["active"] = p["id"] in active
        return {"mode": "points", "total": total, "points": pts}
    cols = 30
    cell = max((east - west) / cols, 1e-6)
    clusters = db.rows(conn, f"""SELECT CAST((lat - ?) / ? AS INTEGER) AS gy, CAST((lon - ?) / ? AS INTEGER) AS gx,
                                 COUNT(*) AS n, AVG(lat) AS lat, AVG(lon) AS lon {base} GROUP BY gy, gx""",
                       [south, cell, west, cell, *params])
    return {"mode": "clusters", "total": total, "clusters": clusters}


def search(conn: sqlite3.Connection, *, query: str | None = None, near_lat: float | None = None,
           near_lon: float | None = None, radius_km: float = 3.0, availability: str | None = None,
           limit: int = 10) -> list[dict]:
    fsql, fparams = _filters(availability, query, None)
    if near_lat is not None and near_lon is not None:
        dlat = radius_km / 111.0
        dlon = radius_km / (111.0 * max(0.1, math.cos(math.radians(near_lat))))
        cand = db.rows(conn, "SELECT * FROM shelters WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?" + fsql,
                       [near_lat - dlat, near_lat + dlat, near_lon - dlon, near_lon + dlon, *fparams])
        for c in cand:
            c["distance_km"] = round(km(near_lat, near_lon, c["lat"], c["lon"]), 2)
        cand = [c for c in cand if c["distance_km"] <= radius_km]
        cand.sort(key=lambda c: (c["distance_km"], c["availability"] != "Całodobowa"))
        return cand[:limit]
    if not fsql:
        return []
    return db.rows(conn, "SELECT * FROM shelters WHERE 1=1" + fsql + " LIMIT ?", [*fparams, limit])


def voivodeships(conn: sqlite3.Connection) -> list[str]:
    return [r["voivodeship"] for r in db.rows(conn, "SELECT DISTINCT voivodeship FROM shelters WHERE voivodeship != '' "
                                                    "ORDER BY voivodeship")]
