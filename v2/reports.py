"""Project report: PDF + CSV (zip) with an AI summary in which every sentence cites log entry ids.

    collect(conn, incident_id)        -> the facts and the log, read once
    summary(conn, data, lang)         -> sentences with citations; the model writes, code checks every cited id
    pdf(data, summ, lang), csv_zip(data, summ)

The model only phrases: it gets the facts and the incident's log entries and must cite entry ids for every sentence.
Code drops cited ids that are not in the list it was given and drops sentences left without a valid citation. With
no model (cloud and local down) the summary is written by code from the same facts, with the same kind of citations.
Readers can check every [#id] against the log table at the end of the PDF and against the hash chain.
"""
from __future__ import annotations

import csv
import io
import json
import sqlite3
import zipfile
from pathlib import Path

from . import clock, rules
from .tools import info, verify_log
from .tools.base import row, rows

FONTS = Path(__file__).with_name("assets") / "fonts"
MAX_ENTRIES = 150                        # newest log entries the model sees (and the PDF prints)
LANG_NAMES = {"pl": "Polish", "en": "English", "uk": "Ukrainian"}

L = {  # report labels: pl, en, uk
    "title": ("Raport z akcji", "Operation report", "Звіт про операцію"),
    "generated": ("Wygenerowano", "Generated", "Створено"),
    "summary": ("Podsumowanie", "Summary", "Підсумок"),
    "by_model": ("napisane przez model {m}; każde zdanie cytuje wpisy dziennika [#id], sprawdzone przez kod",
                 "written by the model {m}; every sentence cites log entries [#id], checked by code",
                 "написано моделлю {m}; кожне речення посилається на записи журналу [#id], перевірено кодом"),
    "by_rules": ("bez modelu: napisane przez kod z tych samych faktów, z cytatami [#id]",
                 "no model: written by code from the same facts, with [#id] citations",
                 "без моделі: написано кодом з тих самих фактів, з посиланнями [#id]"),
    "dropped": ("pominięto {n} zdań modelu bez poprawnego cytatu", "{n} model sentences without a valid citation were dropped",
                "пропущено {n} речень моделі без коректного посилання"),
    "tasks": ("Zadania", "Tasks", "Завдання"), "people": ("Ludzie i zmęczenie", "People and fatigue", "Люди і втома"),
    "stock": ("Zaopatrzenie", "Supplies", "Запаси"), "victims": ("Poszkodowani", "Victims", "Постраждалі"),
    "alerts": ("Otwarte alerty", "Open alerts", "Відкриті тривоги"), "notes": ("Meldunki", "Status notes", "Донесення"),
    "log": ("Dziennik (najnowsze wpisy)", "Log (newest entries)", "Журнал (найновіші записи)"),
    "chain_ok": ("Łańcuch skrótów dziennika nienaruszony ({n} wpisów)", "Log hash chain intact ({n} entries)",
                 "Ланцюг хешів журналу цілий ({n} записів)"),
    "chain_bad": ("ŁAŃCUCH DZIENNIKA NARUSZONY przy wpisie #{id}", "LOG CHAIN BROKEN at entry #{id}",
                  "ЛАНЦЮГ ЖУРНАЛУ ПОРУШЕНО на записі #{id}"),
    "none": ("brak", "none", "немає"),
    "c_task": ("Zadanie", "Task", "Завдання"), "c_status": ("Status", "Status", "Статус"),
    "c_people": ("Ludzie", "People", "Люди"), "c_person": ("Osoba", "Person", "Особа"),
    "c_role": ("Rola", "Role", "Роль"), "c_duty": ("Dyżur", "Duty", "Чергування"), "c_fatigue": ("Zmęczenie", "Fatigue", "Втома"),
    "c_item": ("Pozycja", "Item", "Позиція"), "c_place": ("Miejsce", "Place", "Місце"), "c_qty": ("Ilość", "Qty", "К-сть"),
    "c_min": ("Minimum", "Minimum", "Мінімум"), "c_time": ("Czas (UTC)", "Time (UTC)", "Час (UTC)"),
    "c_kind": ("Rodzaj", "Kind", "Тип"), "c_text": ("Treść", "Text", "Текст"),
}


WORDS = {  # status words shown in Polish / Ukrainian (the database and the log keep English)
    "pl": {"active": "aktywna", "paused": "wstrzymana", "closed": "zamknięta", "injured": "ranni",
           "hospitalized": "w szpitalu", "missing": "zaginieni", "found": "odnalezieni", "other": "inne",
           "open": "otwarte", "staffed": "obsadzone", "unattended": "bez obsady", "overdue": "po terminie", "done": "zrobione",
           "on": "na dyżurze", "off": "poza dyżurem", "resting": "odpoczynek"},
    "uk": {"active": "активна", "paused": "призупинена", "closed": "закрита", "injured": "поранені",
           "hospitalized": "у лікарні", "missing": "зниклі", "found": "знайдені", "other": "інше",
           "open": "відкрите", "staffed": "укомплектоване", "unattended": "без людей", "overdue": "прострочене",
           "done": "виконане", "on": "на чергуванні", "off": "поза чергуванням", "resting": "відпочинок"},
}


def _w(word: str, lang: str) -> str:
    return WORDS.get(lang, {}).get(word, word)


def _l(key: str, lang: str, **kw) -> str:
    text = L[key][{"pl": 0, "en": 1, "uk": 2}.get(lang, 1)]
    return text.format(**kw) if kw else text


# ---------------------------------------------------------------- facts
def collect(conn: sqlite3.Connection, incident_id: int) -> dict:
    inc = row(conn, "SELECT * FROM incidents WHERE id = ?", (incident_id,))
    if not inc:
        raise KeyError(f"no project {incident_id}")
    tasks = rows(conn, "SELECT * FROM tasks WHERE incident_id = ? ORDER BY status = 'done', id", (incident_id,))
    for t in tasks:
        t["people"] = ", ".join(r["name"] for r in rows(conn, "SELECT p.name FROM assignments a JOIN people p ON "
                                                              "p.id = a.person_id WHERE a.task_id = ? AND a.ended_at IS NULL",
                                                        (t["id"],)))
    people = rows(conn, "SELECT p.id, p.name, p.role, p.duty, m.role AS member_role FROM incident_members m JOIN people p "
                        "ON p.id = m.person_id WHERE m.incident_id = ? ORDER BY p.name", (incident_id,))
    on_tasks = {r["person_id"] for r in rows(conn, "SELECT a.person_id FROM assignments a JOIN tasks t ON t.id = a.task_id "
                                                   "WHERE t.incident_id = ? AND a.ended_at IS NULL", (incident_id,))}
    known = {p["id"] for p in people}
    people += rows(conn, f"SELECT id, name, role, duty, 'member' AS member_role FROM people WHERE id IN "
                         f"({','.join('?' * len(on_tasks - known)) or 'NULL'})", tuple(on_tasks - known))
    for p in people:
        p["fatigue"] = rules.fatigue(conn, p["id"])["pct"]
    stock = rows(conn, "SELECT i.name AS item, pl.name AS place, s.qty, i.min_level, i.unit FROM stock s JOIN items i ON "
                       "i.id = s.item_id JOIN places pl ON pl.id = s.place_id WHERE pl.incident_id = ? OR pl.incident_id IS NULL "
                       "ORDER BY pl.name, i.name", (incident_id,))
    log = rows(conn, "SELECT l.id, l.ts, l.kind, l.text, p.name AS actor FROM log l LEFT JOIN people p ON p.id = l.actor_id "
                     "WHERE l.incident_id = ? OR (l.incident_id IS NULL AND l.kind IN ('autopilot', 'seed')) "
                     "ORDER BY l.id DESC LIMIT ?", (incident_id, MAX_ENTRIES))
    return {
        "incident": dict(inc), "tasks": tasks, "people": people, "stock": stock,
        "victims": info.victim_totals(conn, incident_id),
        "alerts": rows(conn, "SELECT id, level, text, created_at FROM alerts WHERE closed_at IS NULL AND "
                             "(incident_id = ? OR incident_id IS NULL) ORDER BY id DESC", (incident_id,)),
        "notes": rows(conn, "SELECT n.created_at, n.importance, n.summary, p.name FROM incident_notes n LEFT JOIN people p "
                            "ON p.id = n.person_id WHERE n.incident_id = ? ORDER BY n.id DESC LIMIT 20", (incident_id,)),
        "log": list(reversed(log)), "chain": verify_log(conn), "generated_at": clock.iso(clock.now()),
    }


def facts_text(d: dict) -> str:
    inc = d["incident"]
    out = [f"Project {inc['name']} ({inc['type']}, {inc['location'] or '?'}), status {inc['status']}, "
           f"started {inc['started_at']} UTC."]
    open_t = [t for t in d["tasks"] if t["status"] != "done"]
    out.append(f"Tasks: {len(open_t)} open, {len(d['tasks']) - len(open_t)} done. " + "; ".join(
        f"{t['title']} [{t['status']}, needs {t['headcount']}] {t['people'] or 'nobody'}" for t in open_t))
    tired = sorted(d["people"], key=lambda p: -p["fatigue"])
    out.append("People by fatigue: " + "; ".join(f"{p['name']} {p['fatigue']}% ({p['duty']})" for p in tired[:10]))
    low = [s for s in d["stock"] if s["qty"] < s["min_level"]]
    out.append("Stock below minimum: " + ("; ".join(f"{s['item']} at {s['place']} {s['qty']:g}/{s['min_level']:g} {s['unit']}"
                                                    for s in low) or "none"))
    out.append(f"Victims: {json.dumps(d['victims'])}.")
    out.append("Open alerts: " + ("; ".join(f"[{a['level']}] {a['text']}" for a in d["alerts"]) or "none"))
    return "\n".join(out)


# ---------------------------------------------------------------- summary
def _check(raw: list, ids: set[int]) -> tuple[list[dict], int]:
    """Keep only cited ids the model was given; drop sentences that end up with none."""
    out, dropped = [], 0
    for s in raw if isinstance(raw, list) else []:
        if not isinstance(s, dict) or not str(s.get("text") or "").strip():
            continue
        cites = []
        for c in s.get("cites") or []:
            try:
                c = int(str(c).lstrip("#"))
            except ValueError:
                continue
            if c in ids and c not in cites:
                cites.append(c)
        if cites:
            out.append({"text": str(s["text"]).strip(), "cites": cites})
        else:
            dropped += 1
    return out, dropped


def _latest(d: dict, *kinds: str, contains: str = "") -> list[int]:
    hit = [e["id"] for e in d["log"] if (not kinds or e["kind"] in kinds) and contains.lower() in e["text"].lower()]
    return hit[-2:]


def rule_summary(d: dict, lang: str) -> list[dict]:
    """No model: sentences built by code from the facts, each citing the log entries behind it."""
    pl = lang == "pl"
    inc, out = d["incident"], []
    first = [d["log"][0]["id"]] if d["log"] else []
    out.append({"text": (f"Akcja „{inc['name']}” ({inc['location'] or '?'}) ma status: {_w(inc['status'], lang)}." if pl else
                         f"Operation \"{inc['name']}\" ({inc['location'] or '?'}) is {inc['status']}."), "cites": first})
    open_t = [t for t in d["tasks"] if t["status"] != "done"]
    bad = [t for t in open_t if t["status"] in ("unattended", "overdue")]
    cites = _latest(d, "task_set_status", "assign", "unassign", "task_create") or first
    out.append({"text": (f"Otwartych zadań: {len(open_t)}" + (f", w tym bez obsady lub po terminie: "
                                                               f"{', '.join(t['title'] for t in bad)}." if bad else ".")
                         if pl else f"{len(open_t)} open tasks" + (f"; unattended or overdue: "
                                                                    f"{', '.join(t['title'] for t in bad)}." if bad else ".")),
                "cites": cites})
    tired = [p for p in sorted(d["people"], key=lambda p: -p["fatigue"]) if p["fatigue"] >= 80]
    if tired:
        out.append({"text": ("Zmęczenie ponad 80 %: " if pl else "Fatigue above 80 %: ") +
                    ", ".join(f"{p['name']} ({p['fatigue']} %)" for p in tired[:5]) + ".",
                    "cites": _latest(d, "person_set_duty", "assign", "unassign", "alert_raise") or first})
    low = [s for s in d["stock"] if s["qty"] < s["min_level"]]
    if low:
        out.append({"text": ("Poniżej minimum: " if pl else "Below minimum: ") +
                    ", ".join(f"{s['item']} ({s['place']}, {s['qty']:g} {s['unit']})" for s in low) + ".",
                    "cites": _latest(d, "stock_adjust", "stock_transfer", "alert_raise") or first})
    if d["victims"]:
        out.append({"text": ("Poszkodowani: " if pl else "Victims: ") +
                    ", ".join(f"{_w(k, lang)} {v}" for k, v in d["victims"].items()) + ".",
                    "cites": _latest(d, "victim_add", "victim_update", "alert_raise") or first})
    if d["alerts"]:
        out.append({"text": (f"Otwartych alertów: {len(d['alerts'])}, najnowszy: {d['alerts'][0]['text']}" if pl else
                             f"{len(d['alerts'])} open alerts, newest: {d['alerts'][0]['text']}"),
                    "cites": _latest(d, "alert_raise") or first})
    return [s for s in out if s["cites"]]


def summary(conn: sqlite3.Connection, d: dict, lang: str = "pl") -> dict:
    from .ai import llm, router
    ids = {e["id"] for e in d["log"]}
    if d["log"] and router.model_ready(conn):
        entries = "\n".join(f"[{e['id']}] {e['ts']} {e['kind']}: {e['text'][:220]}" for e in d["log"])
        system = router.prompt("summary", lang_name=LANG_NAMES.get(lang, lang), n_min=4, n_max=7,
                               facts=facts_text(d), entries=entries)
        try:
            c = llm.chat("main", [{"role": "system", "content": system},
                                  {"role": "user", "content": "Write the summary now."}],
                         json_mode=True, temperature=0.1, max_tokens=1500)
            data = llm.extract_json(c.content) or {}
            sentences, dropped = _check(data.get("sentences"), ids)
            if sentences:
                return {"method": "model", "model": c.model, "sentences": sentences, "dropped": dropped}
        except llm.LLMError:
            pass
    return {"method": "rules", "model": None, "sentences": rule_summary(d, lang), "dropped": 0}


def summary_lines(summ: dict) -> list[str]:
    return [f"{s['text']} " + " ".join(f"[#{c}]" for c in s["cites"]) for s in summ["sentences"]]


# ---------------------------------------------------------------- CSV
def _csv(header: list[str], data: list[list]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(data)
    return ("﻿" + buf.getvalue()).encode("utf-8")          # BOM: Excel opens Polish letters correctly


def csv_zip(d: dict, summ: dict) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("summary.csv", _csv(["sentence", "cites", "method"],
                                       [[s["text"], " ".join(f"#{c}" for c in s["cites"]), summ["method"]]
                                        for s in summ["sentences"]]))
        z.writestr("tasks.csv", _csv(["id", "title", "type", "status", "headcount", "skill", "people", "started_at",
                                      "expected_end", "done_at"],
                                     [[t["id"], t["title"], t["type"], t["status"], t["headcount"], t["skill"] or "",
                                       t["people"], t["started_at"], t["expected_end"] or "", t["done_at"] or ""]
                                      for t in d["tasks"]]))
        z.writestr("people.csv", _csv(["id", "name", "role", "project_role", "duty", "fatigue_pct"],
                                      [[p["id"], p["name"], p["role"], p["member_role"], p["duty"], p["fatigue"]]
                                       for p in d["people"]]))
        z.writestr("stock.csv", _csv(["item", "place", "qty", "min_level", "unit"],
                                     [[s["item"], s["place"], s["qty"], s["min_level"], s["unit"]] for s in d["stock"]]))
        z.writestr("victims.csv", _csv(["status", "count"], [[k, v] for k, v in d["victims"].items()]))
        z.writestr("log.csv", _csv(["id", "ts_utc", "actor", "kind", "text"],
                                   [[e["id"], e["ts"], e["actor"] or "autopilot", e["kind"], e["text"]] for e in d["log"]]))
    return out.getvalue()


# ---------------------------------------------------------------- PDF
def pdf(d: dict, summ: dict, lang: str = "pl") -> bytes:
    from fpdf import FPDF
    from fpdf.enums import XPos, YPos

    doc = FPDF(format="A4")
    doc.set_auto_page_break(True, margin=14)
    doc.add_font("DejaVu", "", str(FONTS / "DejaVuSans.ttf"))
    doc.add_font("DejaVu", "B", str(FONTS / "DejaVuSans-Bold.ttf"))
    doc.set_title(f"{_l('title', lang)}: {d['incident']['name']}")
    doc.add_page()
    nl = {"new_x": XPos.LMARGIN, "new_y": YPos.NEXT}

    def h(text: str, size: float = 12.5) -> None:
        doc.ln(2)
        doc.set_font("DejaVu", "B", size)
        doc.multi_cell(0, 7, text, **nl)
        doc.set_font("DejaVu", "", 9.5)

    def para(text: str, size: float = 9.5) -> None:
        doc.set_font("DejaVu", "", size)
        doc.multi_cell(0, 5, text, **nl)

    def table(header: list[str], data: list[list], widths: list[float]) -> None:
        if not data:
            para(f"— {_l('none', lang)}")
            return
        with doc.table(col_widths=widths, text_align="LEFT", line_height=4.6, first_row_as_headings=True) as t:
            doc.set_font("DejaVu", "", 8)
            r = t.row()
            for c in header:
                r.cell(c)
            for line in data:
                r = t.row()
                for c in line:
                    r.cell("" if c is None else str(c))

    inc = d["incident"]
    doc.set_font("DejaVu", "B", 17)
    doc.multi_cell(0, 9, f"{_l('title', lang)}: {inc['name']}", **nl)
    para(f"{inc['type']} · {inc['location'] or '—'} · {_w(inc['status'], lang)} · {_l('generated', lang)} "
         f"{d['generated_at'].replace('T', ' ')} UTC")
    ch = d["chain"]
    para(_l("chain_ok", lang, n=ch["checked"]) if ch["ok"] else _l("chain_bad", lang, id=ch["first_bad_id"]))

    h(_l("summary", lang))
    para(_l("by_model", lang, m=summ["model"]) if summ["method"] == "model" else _l("by_rules", lang), 8)
    if summ.get("dropped"):
        para(_l("dropped", lang, n=summ["dropped"]), 8)
    doc.ln(1)
    for line in summary_lines(summ):
        para(f"• {line}", 10)

    h(_l("tasks", lang))
    table([_l("c_task", lang), _l("c_status", lang), "#", _l("c_people", lang)],
          [[t["title"], _w(t["status"], lang), t["headcount"], t["people"] or "—"] for t in d["tasks"]], [70, 22, 10, 80])
    h(_l("people", lang))
    table([_l("c_person", lang), _l("c_role", lang), _l("c_duty", lang), _l("c_fatigue", lang)],
          [[p["name"], p["member_role"], _w(p["duty"], lang), f"{p['fatigue']} %"]
           for p in sorted(d["people"], key=lambda p: -p["fatigue"])],
          [70, 35, 35, 42])
    h(_l("stock", lang))
    table([_l("c_item", lang), _l("c_place", lang), _l("c_qty", lang), _l("c_min", lang)],
          [[s["item"], s["place"], f"{s['qty']:g} {s['unit']}" + (" ⚠" if s["qty"] < s["min_level"] else ""),
            f"{s['min_level']:g}"] for s in d["stock"]], [55, 70, 32, 25])
    h(_l("victims", lang))
    para(", ".join(f"{_w(k, lang)}: {v}" for k, v in d["victims"].items()) or f"— {_l('none', lang)}")
    h(_l("alerts", lang))
    table(["#", _l("c_kind", lang), _l("c_text", lang)], [[a["id"], a["level"], a["text"]] for a in d["alerts"]], [12, 22, 148])
    if d["notes"]:
        h(_l("notes", lang))
        table([_l("c_time", lang), "!", _l("c_text", lang)],
              [[n["created_at"], n["importance"], f"{n['summary']} ({n['name'] or '—'})"] for n in d["notes"]], [32, 18, 132])
    h(_l("log", lang))
    table(["#", _l("c_time", lang), _l("c_kind", lang), _l("c_text", lang)],
          [[e["id"], e["ts"].replace("T", " "), e["kind"], f"{e['text']} — {e['actor'] or 'autopilot'}"] for e in d["log"]],
          [12, 32, 30, 108])
    return bytes(doc.output())


def build(conn: sqlite3.Connection, incident_id: int, lang: str = "pl") -> tuple[dict, dict]:
    d = collect(conn, incident_id)
    return d, summary(conn, d, lang)
