"""Project report export: PDF and a ZIP of CSV files, built from the same data.

Sections: AI summary (every sentence cites log entries as [#id], checked by code),
status updates, task log + current tasks, communications log, resource status
(sites, stock, forecasts, reservations, assets) and the audit-chain check.
"""
from __future__ import annotations

import csv
import io
import json
import sqlite3
import zipfile

from fpdf import FPDF
from fpdf.enums import XPos, YPos
from fpdf.fonts import FontFace

from .. import config, db, logbook
from ..i18n import local, t
from . import inventory as inv
from . import projects as prj

PDF_LOG_LIMIT = 250


def latest_summary(conn: sqlite3.Connection, project_id: int, lang: str) -> dict | None:
    r = db.row(conn, "SELECT * FROM reports WHERE project_id = ? AND lang = ? ORDER BY id DESC LIMIT 1",
               (project_id, lang))
    if r:
        r["sentences"] = json.loads(r["summary"])
    return r


def collect(conn: sqlite3.Connection, project_id: int, lang: str, summary: dict | None = None) -> dict:
    p = prj.project(conn, project_id)
    if not p:
        raise ValueError("project not found")
    log = logbook.entries(conn, project_id, limit=100000, include_global=False)
    sites = prj.sites(conn, project_id)
    site_ids = [s["id"] for s in sites]
    stock = []
    for w in inv.warehouses(conn):
        for s in inv.stock_summary(conn, "warehouse", w["id"]):
            stock.append({"location": w["name"], **s})
    for s in sites:
        for row in inv.stock_summary(conn, "site", s["id"]):
            stock.append({"location": s["name"], **row})
    forecasts = []
    for s in sites:
        if s["status"] == "closed":
            continue
        for f in inv.forecast_site(conn, s["id"]):
            forecasts.append({"site": s["name"], **f})
    return {
        "project": p, "lang": lang, "generated_at": db.ts(), "summary": summary,
        "log": log,
        "status": [e for e in log if e["kind"] == "status"],
        "task_log": [e for e in log if e["kind"] == "task"],
        "comms": [e for e in log if e["kind"] == "comm"],
        "tasks": prj.tasks(conn, project_id),
        "sites": sites, "site_ids": site_ids,
        "stock": stock, "forecasts": forecasts,
        "reservations": inv.reservations(conn, status=None, project_id=project_id),
        "assets": inv.assets(conn, project_id),
        "chain": logbook.verify_chain(conn),
    }


# ---------------------------------------------------------------- CSV
def _csv(rows: list[dict], columns: list[tuple[str, str]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow([label for _, label in columns])
    for r in rows:
        w.writerow(["" if r.get(k) is None else r.get(k) for k, _ in columns])
    return ("﻿" + buf.getvalue()).encode("utf-8")  # BOM so Excel reads UTF-8


def csv_zip(data: dict) -> bytes:
    lang = data["lang"]
    log_rows = [{**e, "local_time": local(e["ts"], "%Y-%m-%d %H:%M:%S")} for e in data["log"]]
    summary_rows = []
    if data["summary"]:
        for i, s in enumerate(data["summary"]["sentences"], 1):
            summary_rows.append({"n": i, "text": s["text"], "cites": " ".join(f"#{c}" for c in s["cites"]),
                                 "supported": {True: "yes", False: "NO", None: "unchecked"}[s.get("supported")]})
    files = {
        "summary.csv": _csv(summary_rows, [("n", "#"), ("text", "sentence"), ("cites", "log_entries"),
                                           ("supported", "verified")]),
        "log.csv": _csv(log_rows, [("id", "log_id"), ("ts", "utc"), ("local_time", "local_time"), ("kind", "kind"),
                                   ("actor_label", "actor"), ("text", "text"), ("hash", "sha256")]),
        "status_updates.csv": _csv(data["status"], [("id", "log_id"), ("ts", "utc"), ("actor_label", "actor"),
                                                    ("text", "text")]),
        "task_log.csv": _csv(data["task_log"], [("id", "log_id"), ("ts", "utc"), ("actor_label", "actor"),
                                                ("text", "text")]),
        "communications.csv": _csv(data["comms"], [("id", "log_id"), ("ts", "utc"), ("actor_label", "actor"),
                                                   ("text", "text"), ("data", "meta")]),
        "tasks.csv": _csv(data["tasks"], [("id", "task_id"), ("title", "title"), ("status", "status"),
                                          ("priority", "priority"), ("severity", "severity"),
                                          ("people_affected", "people"), ("vulnerable", "vulnerable"),
                                          ("assignee_name", "assignee"), ("site_name", "site"),
                                          ("skill_name", "required_skill"), ("created_at", "created_utc")]),
        "sites.csv": _csv(data["sites"], [("id", "site_id"), ("name", "name"), ("shelter_id", "psp_id"),
                                          ("status", "status"), ("occupancy", "occupancy"), ("capacity", "capacity"),
                                          ("vulnerable", "vulnerable"), ("power", "power"), ("team_name", "team"),
                                          ("manager_name", "manager"), ("lat", "lat"), ("lon", "lon")]),
        "stock.csv": _csv(data["stock"], [("location", "location"), ("name", "item"), ("unit", "unit"),
                                          ("on_hand", "on_hand"), ("reserved", "reserved"), ("available", "available"),
                                          ("expired", "expired"), ("nearest_expiry", "nearest_expiry")]),
        "forecast.csv": _csv(data["forecasts"], [("site", "site"), ("item", "item"), ("unit", "unit"),
                                                 ("on_hand", "on_hand"), ("incoming", "incoming"),
                                                 ("rate_per_h", "use_per_hour"), ("hours_left", "hours_left"),
                                                 ("status", "status"), ("need_for_24h", "need_for_24h")]),
        "reservations.csv": _csv(data["reservations"], [("id", "id"), ("item_name", "item"), ("qty", "qty"),
                                                        ("unit", "unit"), ("warehouse_name", "from"),
                                                        ("site_name", "for_site"), ("priority", "priority"),
                                                        ("status", "status"), ("created_at", "created_utc")]),
        "assets.csv": _csv(data["assets"], [("id", "id"), ("name", "name"), ("kind", "kind"), ("status", "status"),
                                            ("location_name", "location"), ("fuel_now", "fuel_l"),
                                            ("runtime_h", "runtime_h")]),
    }
    readme = (f"{data['project']['name']} — {t('r_generated', lang)} {local(data['generated_at'], '%Y-%m-%d %H:%M')}\n"
              f"{t('r_chain', lang)}: {'OK' if data['chain']['ok'] else 'BROKEN at #' + str(data['chain']['first_bad_id'])}"
              f" ({data['chain']['checked']})\n"
              "Encoding: UTF-8 with BOM. Times: UTC column plus local time (" + config.TIMEZONE + ").\n")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("README.txt", readme)
        for name, content in files.items():
            z.writestr(name, content)
    return out.getvalue()


# ---------------------------------------------------------------- PDF
class _PDF(FPDF):
    footer_text = ""

    def footer(self) -> None:
        self.set_y(-12)
        self.set_font("DejaVu", "", 7)
        self.set_text_color(110, 110, 110)
        self.cell(0, 5, f"{self.footer_text}   ·   {self.page_no()}/{{nb}}", align="C")


def _section(pdf: FPDF, title: str) -> None:
    pdf.ln(3)
    pdf.set_font("DejaVu", "B", 12)
    pdf.set_text_color(20, 40, 70)
    pdf.cell(0, 8, title, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_draw_color(20, 40, 70)
    pdf.line(pdf.l_margin, pdf.get_y(), pdf.w - pdf.r_margin, pdf.get_y())
    pdf.ln(1.5)
    pdf.set_text_color(0, 0, 0)
    pdf.set_font("DejaVu", "", 8.5)


def _table(pdf: FPDF, header: list[str], rows: list[list], widths: tuple) -> None:
    if not rows:
        pdf.set_font("DejaVu", "", 8.5)
        pdf.cell(0, 5, "—", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        return
    pdf.set_font("DejaVu", "", 7.5)
    with pdf.table(col_widths=widths, text_align="LEFT", line_height=4.2, first_row_as_headings=True,
                   headings_style=FontFace(emphasis="BOLD", fill_color=(234, 238, 245))) as table:
        h = table.row()
        for c in header:
            h.cell(c)
        for r in rows:
            row = table.row()
            for c in r:
                row.cell("" if c is None else str(c))
    pdf.set_font("DejaVu", "", 8.5)


def _log_rows(entries: list[dict]) -> list[list]:
    return [[f"#{e['id']}", local(e["ts"]), e["actor_label"], e["text"]] for e in entries[-PDF_LOG_LIMIT:]]


def pdf(data: dict) -> bytes:
    lang = data["lang"]
    p = data["project"]
    doc = _PDF(orientation="P", unit="mm", format="A4")
    fonts = config.ASSETS_DIR / "fonts"
    doc.add_font("DejaVu", "", str(fonts / "DejaVuSans.ttf"))
    doc.add_font("DejaVu", "B", str(fonts / "DejaVuSans-Bold.ttf"))
    doc.set_auto_page_break(True, 16)
    doc.set_margins(14, 14, 14)
    chain = data["chain"]
    doc.footer_text = (f"Łącznik · {p['name']} · {t('r_chain', lang)}: "
                       f"{'OK' if chain['ok'] else '!!! #' + str(chain['first_bad_id'])}")
    doc.set_title(f"{p['name']} — {t('r_title', lang)}")
    doc.add_page()

    doc.set_font("DejaVu", "B", 17)
    doc.multi_cell(0, 8, f"{t('r_title', lang)}: {p['name']}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    doc.set_font("DejaVu", "", 9)
    doc.set_text_color(80, 80, 80)
    doc.multi_cell(0, 5, f"{p['org_name']} · {t('r_area', lang)}: {p['area'] or '—'} · {t('r_status', lang)}: {t('prs_' + p['status'], lang)}\n"
                         f"{t('r_period', lang)}: {local(p['starts_at'], '%Y-%m-%d %H:%M')} – "
                         f"{local(p['ends_at'], '%Y-%m-%d %H:%M') if p['ends_at'] else t('r_ongoing', lang)} · "
                         f"{t('r_generated', lang)}: {local(data['generated_at'], '%Y-%m-%d %H:%M')} ({config.TIMEZONE})",
                   new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    doc.set_text_color(0, 0, 0)

    # summary
    _section(doc, t("r_summary", lang))
    s = data["summary"]
    if s:
        doc.set_font("DejaVu", "", 7.5)
        doc.set_text_color(90, 90, 90)
        doc.multi_cell(0, 4, t("r_summary_note", lang, method=s["method"], n=len(s["sentences"])),
                       new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        doc.set_text_color(0, 0, 0)
        doc.set_font("DejaVu", "", 9.5)
        for sent in s["sentences"]:
            cites = " ".join(f"[#{c}]" for c in sent["cites"])
            mark = "" if sent.get("supported") is not False else "  ⚠ " + t("r_unsupported", lang)
            doc.multi_cell(0, 5.2, f"• {sent['text']} {cites}{mark}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    else:
        doc.multi_cell(0, 5, t("r_no_summary", lang), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    _section(doc, t("r_sites", lang))
    _table(doc, [t("r_site", lang), "PSP", t("r_occupancy", lang), t("r_vulnerable", lang), t("r_power", lang),
                 t("r_team", lang), t("r_status", lang)],
           [[x["name"], x["shelter_id"] or "—", f"{x['occupancy']}/{x['capacity']}", x["vulnerable"],
             t("power_" + x["power"], lang), x["team_name"] or "—", t("ss_" + x["status"], lang)] for x in data["sites"]],
           (52, 28, 20, 16, 18, 24, 16))

    _section(doc, t("r_forecast", lang))
    _table(doc, [t("r_site", lang), t("r_item", lang), t("r_on_hand", lang), t("r_rate", lang), t("r_hours_left", lang),
                 t("r_need24", lang), t("r_status", lang)],
           [[f["site"], f["item"], f"{f['on_hand']} {f['unit']}", f["rate_per_h"],
             f["hours_left"] if f["hours_left"] is not None else "∞", f"{f['need_for_24h']} {f['unit']}",
             t("fs_" + f["status"], lang)]
            for f in data["forecasts"]],
           (44, 34, 22, 18, 18, 24, 18))

    _section(doc, t("r_stock", lang))
    _table(doc, [t("r_location", lang), t("r_item", lang), t("r_on_hand", lang), t("r_reserved", lang),
                 t("r_available", lang), t("r_expired", lang), t("r_expiry", lang)],
           [[x["location"], x["name"], f"{x['on_hand']} {x['unit']}", x["reserved"], x["available"], x["expired"],
             x["nearest_expiry"] or "—"] for x in data["stock"]],
           (44, 38, 22, 18, 20, 18, 22))

    _section(doc, t("r_reservations", lang))
    _table(doc, ["#", t("r_item", lang), t("r_qty", lang), t("r_from", lang), t("r_for", lang), t("r_priority", lang),
                 t("r_status", lang)],
           [[r["id"], r["item_name"], f"{inv._fmt(r['qty'])} {r['unit']}", r["warehouse_name"], r["site_name"] or "—",
             r["priority"], t("rs_" + r["status"], lang)] for r in data["reservations"]],
           (10, 40, 22, 36, 40, 16, 18))

    _section(doc, t("r_assets", lang))
    _table(doc, [t("r_asset", lang), t("r_status", lang), t("r_location", lang), t("r_fuel", lang),
                 t("r_runtime", lang)],
           [[a["name"], t("as2_" + a["status"], lang), a["location_name"], a["fuel_now"] if a["fuel_now"] is not None else "—",
             a["runtime_h"] if a["runtime_h"] is not None else "—"] for a in data["assets"]],
           (60, 24, 50, 22, 26))

    _section(doc, t("r_tasks", lang))
    _table(doc, ["#", t("r_task", lang), t("r_priority", lang), t("r_status", lang), t("r_assignee", lang),
                 t("r_site", lang)],
           [[x["id"], x["title"], x["priority"], t("st_" + x["status"], lang), x["assignee_name"] or "—", x["site_name"] or "—"]
            for x in data["tasks"]],
           (10, 72, 18, 22, 30, 30))

    for key, entries in (("r_status_updates", data["status"]), ("r_task_log", data["task_log"]),
                         ("r_comms", data["comms"])):
        _section(doc, t(key, lang) + (f" ({t('r_last', lang)} {PDF_LOG_LIMIT})" if len(entries) > PDF_LOG_LIMIT else ""))
        _table(doc, ["#", t("r_time", lang), t("r_actor", lang), t("r_text", lang)], _log_rows(entries),
               (14, 22, 34, 112))

    _section(doc, t("r_chain", lang))
    doc.multi_cell(0, 5, (t("r_chain_ok", lang, n=chain["checked"], head=chain.get("head", "")[:16]) if chain["ok"]
                          else t("r_chain_bad", lang, id=chain["first_bad_id"])), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    return bytes(doc.output())
