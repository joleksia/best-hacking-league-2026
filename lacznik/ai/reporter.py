"""AI summary for project reports, with citations that are checked.

1. A snapshot of computed facts (occupancy, supply hours, generators, tasks) is written to
   the log first, so numbers the model uses can be cited like any other entry.
2. The model writes short sentences, each citing log entries by id.
3. Code drops citations to ids that were not given, flags sentences with no valid citation,
   and flags numbers that do not appear in the cited entries.
4. A verifier model checks every sentence against the text of the entries it cites.
Without a model, a deterministic summary is built from the same entries (method 'rules').
"""
from __future__ import annotations

import json
import re
import sqlite3

from .. import db, logbook
from ..i18n import LANG_NAMES, local, t
from ..services import fatigue as fat
from ..services import inventory as inv
from ..services import projects as prj
from . import llm

SYSTEM = """You write the summary section of an operational report for a crisis operation.
Use ONLY the log entries provided. Write {n} short factual sentences in {language}, most important first:
current state of shelters and supplies, risks, what was done, what is still open.
Each sentence cites 1-3 supporting entries by id in "cites". Keep numbers exactly as in the entries.
No speculation, no advice, no information that is not in the entries.
Answer with JSON only: {{"sentences": [{{"text": "...", "cites": [12, 15]}}]}}"""

CHECK = """You verify an AI-written report summary. For each sentence you get the text of the log entries it cites.
A sentence is supported only if everything it states (including every number and name) follows from its cited
entries. Answer with JSON only: {"results": [{"n": 1, "supported": true, "reason": "<max 15 words>"}]}"""

_NUM = re.compile(r"(?<![\d:])\d+(?:[.,]\d+)?(?![\d:])")
_TIME = re.compile(r"\b\d{1,2}:\d{2}\b")
_INLINE_CITE = re.compile(r"\s*\[#?\d+(?:\s*[,;]\s*#?\d+)*\]")


def snapshot(conn: sqlite3.Connection, project_id: int) -> int:
    parts = []
    for s in prj.sites(conn, project_id, open_only=True):
        crit = [f"{f['item']} {f['hours_left']} h" + (f" (w drodze {inv._fmt(f['incoming'])} {f['unit']})"
                                                      if f["incoming"] else "")
                for f in inv.forecast_site(conn, s["id"]) if f["status"] in ("critical", "low")]
        parts.append(f"{s['name']}: {s['occupancy']}/{s['capacity']} osób, wrażliwych {s['vulnerable']}"
                     + (f"; zapasy poniżej 24 h: {', '.join(crit)}" if crit else "; zapasy powyżej 24 h"))
    for a in inv.assets(conn, project_id):
        if a["runtime_h"] is not None and a["status"] == "in_use":
            parts.append(f"{a['name']}: paliwa na {a['runtime_h']} h")
    tasks = prj.tasks(conn, project_id, open_only=True)
    urgent = [x for x in tasks if x["status"] == "open" and x["priority"] >= 16]
    parts.append(f"zadania otwarte: {len(tasks)}, pilne bez wykonawcy: {len(urgent)}")
    red = [r["person"]["full_name"] for r in fat.board(conn) if r["fatigue"]["level"] == "red"]
    parts.append(f"osoby w czerwonej strefie zmęczenia: {len(red)}" + (f" ({', '.join(red)})" if red else ""))
    return logbook.add(conn, "resource", "Migawka stanu (wyliczona przez system): " + "; ".join(parts) + ".",
                       project_id=project_id, actor_label="Łącznik (wyliczenie)")


def _numbers(text: str) -> set[str]:
    text = _TIME.sub(" ", text)
    return {n.replace(",", ".") for n in _NUM.findall(text)}


def check_numbers(sentence: str, cited_texts: list[str]) -> list[str]:
    """Numbers in the sentence that appear in none of the cited entries."""
    pool: set[str] = set()
    for txt in cited_texts:
        pool |= _numbers(txt)
    return sorted(n for n in _numbers(sentence) if n not in pool and not (len(n) == 1 and n.isdigit()))


def _verify(sentences: list[dict], by_id: dict[int, dict]) -> str | None:
    for role in ("verifier_1", "verifier_2"):
        if not llm.available(role):
            continue
        payload = [{"n": i + 1, "sentence": s["text"],
                    "entries": [f"#{c}: {by_id[c]['text']}" for c in s["cites"]]} for i, s in enumerate(sentences)]
        try:
            c = llm.chat(role, [{"role": "system", "content": CHECK},
                                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)[:20000]}],
                         json_mode=True, temperature=0.0, max_tokens=3000)
        except llm.LLMError:
            continue
        data = llm.extract_json(c.content) or {}
        for r in data.get("results") or []:
            try:
                i = int(r.get("n")) - 1
            except (TypeError, ValueError):
                continue
            if 0 <= i < len(sentences) and sentences[i]["supported"] is not False:
                sentences[i]["supported"] = bool(r.get("supported"))
                if not r.get("supported"):
                    sentences[i]["note"] = str(r.get("reason", ""))[:200]
        return c.model
    return None


def _llm_summary(entries: list[dict], lang: str) -> tuple[list[dict], str]:
    lines = [f"#{e['id']} [{e['kind']}] {local(e['ts'])} {e['actor_label']}: {e['text']}" for e in entries]
    c = llm.chat("reporter", [{"role": "system", "content": SYSTEM.format(n="6-9", language=LANG_NAMES[lang])},
                              {"role": "user", "content": "\n".join(lines)[:30000]}],
                 json_mode=True, temperature=0.1, max_tokens=4000)
    data = llm.extract_json(c.content) or {}
    by_id = {e["id"]: e for e in entries}
    out = []
    for s in (data.get("sentences") or [])[:12]:
        if not isinstance(s, dict):
            continue
        text = _INLINE_CITE.sub("", str(s.get("text", ""))).strip()
        if not text:
            continue
        cites = []
        for x in s.get("cites") or []:
            try:
                x = int(str(x).lstrip("#"))
            except ValueError:
                continue
            if x in by_id and x not in cites:
                cites.append(x)
        sent = {"text": text, "cites": cites[:4], "supported": None if cites else False}
        if not cites:
            sent["note"] = "no valid citation"
        else:
            missing = check_numbers(text, [by_id[x]["text"] for x in cites])
            if missing:
                sent["supported"] = False
                sent["note"] = "numbers not in cited entries: " + ", ".join(missing)
        out.append(sent)
    if not out:
        raise llm.LLMError("model returned no usable sentences")
    checker = _verify(out, by_id)
    return out, c.model + (f" + check {checker}" if checker else "")


def _rules_summary(conn: sqlite3.Connection, entries: list[dict], snap_id: int, lang: str) -> list[dict]:
    out: list[dict] = []

    def last(kind: str, pred=lambda e: True) -> dict | None:
        for e in reversed(entries):
            if e["kind"] == kind and pred(e):
                return e
        return None

    st = last("status")
    if st:
        out.append({"text": t("s_status", lang, text=st["text"]), "cites": [st["id"]], "supported": True})
    snap = next((e for e in entries if e["id"] == snap_id), None)
    if snap:
        out.append({"text": t("s_snapshot", lang, text=snap["text"].split(": ", 1)[-1]), "cites": [snap_id],
                    "supported": True})
    for e in reversed(entries):
        if e["kind"] == "shelter" and e["text"].startswith("Obłożenie"):
            out.append({"text": t("s_occupancy", lang, text=e["text"]), "cites": [e["id"]], "supported": True})
            break
    ai_done = [e for e in entries if e["kind"] == "ai" and e["text"].startswith("Propozycja") and "→ wykonano" in e["text"]]
    if ai_done:
        out.append({"text": t("s_ai", lang, n=len(ai_done), text=ai_done[-1]["text"]),
                    "cites": [e["id"] for e in ai_done[-3:]], "supported": True})
    tk = last("task")
    if tk:
        out.append({"text": t("s_task", lang, text=tk["text"]), "cites": [tk["id"]], "supported": True})
    cm = last("comm")
    if cm:
        out.append({"text": t("s_comm", lang, text=cm["text"]), "cites": [cm["id"]], "supported": True})
    return out


def generate(conn: sqlite3.Connection, project_id: int, lang: str, use_ai: bool = True) -> dict:
    snap_id = snapshot(conn, project_id)
    entries = [e for e in logbook.entries(conn, project_id, limit=160, include_global=False) if e["kind"] != "ai"
               or "wykonano" in e["text"]]
    method = "rules"
    sentences: list[dict] | None = None
    if use_ai and db.get_setting(conn, "ai_mode", "auto") != "rules" and llm.available("reporter"):
        try:
            sentences, method = _llm_summary(entries, lang)
        except llm.LLMError:
            sentences = None
    if sentences is None:
        sentences, method = _rules_summary(conn, entries, snap_id, lang), "rules"
    last_id = db.scalar(conn, "SELECT MAX(id) FROM log")
    log_id = logbook.add(conn, "system", f"Wygenerowano podsumowanie raportu ({lang}, metoda: {method}, "
                                         f"zdań: {len(sentences)}).", project_id=project_id)
    with db.tx(conn):
        rid = db.insert(conn, "reports", {"project_id": project_id, "lang": lang, "summary": db.dumps(sentences),
                                          "method": method, "last_log_id": last_id, "log_id": log_id})
    return {"id": rid, "sentences": sentences, "method": method, "snapshot_id": snap_id}
