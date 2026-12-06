"""The language model's whole job in v2 (TREE 2): understand a message, pick the goal, phrase answers, translate.

    message -> router prompt (P1): translate + classify -> JSON
      goal              -> code resolves names to records -> the recipe runs as the person (rule 1: they win)
      big_goal          -> planner and verifier (TREE 9, ai/planner.py)
      question          -> state snapshot -> answer prompt (P5) in the person's language
      volunteer_report  -> report prompt (P6): summary + importance -> note / approval / alert
      unclear/forbidden -> one short reply, nothing changes

Everything the model returns is checked by code: unknown tools, unknown arguments and names that match nobody or
several records become a question instead of an action. Without any model (cloud and local down), messages are not
guessed: the person gets the forms, and volunteer reports are kept as plain notes.
"""
from __future__ import annotations

import inspect
import json
import os
import re
import sqlite3
import typing
from pathlib import Path

from .. import approvals, clock, db, rules
from ..recipes import BigChange
from ..tools import REGISTRY, ToolError, info
from ..tools.base import VOLUNTEER_TOOLS, log, row, rows
from ..tools.people import _fold
from . import llm

PROMPTS = Path(__file__).with_name("prompts")
PROMPT_LANG = os.environ.get("LACZNIK_PROMPT_LANG", "en")          # Q18: Polish and English prompts
LANG_NAMES = {"pl": "Polish", "en": "English", "uk": "Ukrainian"}
KINDS = ("goal", "big_goal", "question", "volunteer_report", "unclear", "forbidden")
PERSON_ARGS = ("person_id", "person_out", "person_in")


def prompt(name: str, **kw) -> str:
    path = PROMPTS / f"{name}.{PROMPT_LANG}.md"
    if not path.exists():
        path = PROMPTS / f"{name}.en.md"
    return path.read_text(encoding="utf-8").format(**kw)


# ---------------------------------------------------------------- tool catalog for the prompt
def _signature(fn) -> str:
    hints = typing.get_type_hints(fn)
    parts = []
    for name, p in list(inspect.signature(fn).parameters.items())[2:]:
        t = str(hints.get(name, "")).replace("typing.", "").replace("<class '", "").replace("'>", "")
        if name in PERSON_ARGS or name == "person_ids" or name.endswith("_id"):
            t = "names" if name == "person_ids" else "name"
        opt = "" if p.default is inspect.Parameter.empty else "?"
        parts.append(f"{name}{opt}: {t}")
    return ", ".join(parts)


def _doc_lines(doc: str) -> str:
    lines = [ln.strip() for ln in doc.splitlines() if ln.strip()]
    keep = [lines[0]] if lines else []
    keep += [ln for ln in lines if ln.startswith(("Needs:", "Does:"))]
    return " ".join(keep)


def catalog(kind: str) -> str:
    out = []
    for t in REGISTRY.values():
        if (kind == "recipe") == (t.kind == "recipe") and t.kind != "read" and t.name not in ("alert_raise",):
            out.append(f"- {t.name}({_signature(t.fn)}): {_doc_lines(t.doc)}")
    return "\n".join(out)


def context(conn: sqlite3.Connection) -> str:
    lines = []
    for inc in rows(conn, "SELECT id, name, type FROM incidents WHERE status = 'active' ORDER BY id"):
        titles = [t["title"] for t in rows(conn, "SELECT title FROM tasks WHERE incident_id = ? AND status != 'done'",
                                           (inc["id"],))]
        lines.append(f"- {inc['name']} ({inc['type']}): " + ("; ".join(titles) or "no open tasks"))
    lines = lines or ["- no active project"]
    lines.append("Items: " + "; ".join(r["name"] for r in rows(conn, "SELECT name FROM items ORDER BY name")))
    lines.append("Places: " + "; ".join(r["name"] for r in rows(conn, "SELECT name FROM places ORDER BY name")))
    return "\n".join(lines)


# ---------------------------------------------------------------- names -> records
class Unclear(Exception):
    """A name matched nobody or several records: ask instead of acting."""


def _one(matches: list[dict], what: str, name: str) -> int:
    if len(matches) == 1:
        return matches[0]["id"]
    exact = [m for m in matches if _fold(m["name"]) == _fold(name)]
    if len(exact) == 1:
        return exact[0]["id"]
    if not matches:
        raise Unclear(f"No {what} called '{name}'.")
    raise Unclear(f"Which {what}: " + ", ".join(m["name"] for m in matches[:6]) + "?")


def _person(conn, value) -> int:
    if isinstance(value, int) or (isinstance(value, str) and value.isdigit()):
        if row(conn, "SELECT id FROM people WHERE id = ?", (int(value),)):
            return int(value)
    want = _fold(str(value))
    found = [r for r in rows(conn, "SELECT id, name FROM people WHERE active = 1 ORDER BY name") if want and
             (want in _fold(r["name"]) or all(w in _fold(r["name"]) for w in want.split()))]
    return _one(found, "person", str(value))


def _task(conn, value, incident_id: int | None) -> int:
    if isinstance(value, int) or (isinstance(value, str) and value.isdigit()):
        if row(conn, "SELECT id FROM tasks WHERE id = ?", (int(value),)):
            return int(value)
    want = _fold(str(value))
    sql = "SELECT id, title AS name FROM tasks WHERE status != 'done'" + (" AND incident_id = ?" if incident_id else "")
    found = [r for r in rows(conn, sql, (incident_id,) if incident_id else ()) if want and want in _fold(r["name"])]
    return _one(found, "task", str(value))


def _incident(conn, value) -> int:
    if isinstance(value, int) or (isinstance(value, str) and value.isdigit()):
        if row(conn, "SELECT id FROM incidents WHERE id = ?", (int(value),)):
            return int(value)
    want = _fold(str(value))
    found = [r for r in rows(conn, "SELECT id, name FROM incidents ORDER BY status = 'closed', id DESC")
             if want and want in _fold(r["name"])]
    return _one(found, "project", str(value))


def _stem_match(want: str, name: str) -> bool:
    """'szkoły' finds 'Szkoła Podstawowa nr 2', 'wody' finds 'woda 1.5 l': each word of the request starts like a
    word of the name (Polish endings vary)."""
    words = [w for w in _fold(want).replace(",", " ").split() if len(w) >= 3]
    have = _fold(name).split()
    return bool(words) and all(any(h.startswith(w[:max(3, len(w) - 2)]) for h in have) for w in words)


def _canonical(conn, table: str, value: str) -> str:
    """Existing item/place name for a loose one; unknown names stay as written (the recipe creates them, TREE 6)."""
    names = [r["name"] for r in rows(conn, f"SELECT name FROM {table}")]
    if value in names:
        return value
    hits = [n for n in names if _fold(value) in _fold(n)] or [n for n in names if _stem_match(value, n)]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        raise Unclear(f"Which one: {', '.join(hits[:6])}?")
    return value


def resolve(conn: sqlite3.Connection, recipe: str, args: dict) -> dict:
    """Check the model's arguments against the tool's signature and turn names into ids."""
    fn = REGISTRY[recipe].fn
    params = list(inspect.signature(fn).parameters.items())[2:]
    known = {n for n, _ in params}
    # force never comes from the model's arguments: only the person's own word (router "force") or an approval
    out = {k: v for k, v in (args or {}).items() if k in known and k != "force" and v not in (None, "")}
    if "incident_id" in out:
        out["incident_id"] = _incident(conn, out["incident_id"])
    elif "incident_id" in known:
        active = rows(conn, "SELECT id FROM incidents WHERE status = 'active'")
        if len(active) == 1 and dict(params)["incident_id"].default is inspect.Parameter.empty:
            out["incident_id"] = active[0]["id"]               # one active project: it is the one meant
    for k in PERSON_ARGS:
        if k in out:
            out[k] = _person(conn, out[k])
    if "person_ids" in out:
        names = out["person_ids"] if isinstance(out["person_ids"], list) else [out["person_ids"]]
        out["person_ids"] = [_person(conn, n) for n in names]
    if "task_id" in out:
        out["task_id"] = _task(conn, out["task_id"], out.get("incident_id"))
    if "item" in out and isinstance(out["item"], str):
        out["item"] = _canonical(conn, "items", out["item"])
    for k in ("place", "from_place", "to_place"):
        if k in out and isinstance(out[k], str) and REGISTRY[recipe].kind == "recipe":
            out[k] = _canonical(conn, "places", out[k])
    missing = [n for n, p in params if p.default is inspect.Parameter.empty and n not in out]
    if missing:
        raise Unclear(f"{recipe.replace('_', ' ')} needs: {', '.join(missing)}.")
    return out


# ---------------------------------------------------------------- model calls
HISTORY_TURNS = 4          # earlier exchanges of the same person sent with a message, so follow-ups make sense


def _turns(history: list[dict] | None) -> list[dict]:
    """The person's own earlier exchanges as chat messages (their text, then what the assistant answered)."""
    out = []
    for h in (history or [])[-HISTORY_TURNS:]:
        out.append({"role": "user", "content": str(h.get("text") or "")[:1000]})
        out.append({"role": "assistant", "content": "\n".join(map(str, h.get("lines") or []))[:1000] or "(no answer)"})
    return out


def _json(role: str, system: str, user: str, history: list[dict] | None = None) -> dict:
    c = llm.chat(role, [{"role": "system", "content": system}, *_turns(history), {"role": "user", "content": user}],
                 json_mode=True, temperature=0.1, max_tokens=1500)
    data = llm.extract_json(c.content)
    if data is None:
        raise llm.LLMError(f"{c.model} did not answer with JSON")
    data["_model"] = c.model
    return data


def model_ready(conn: sqlite3.Connection) -> bool:
    llm.sync_cloud_switch(conn)
    return llm.available("main")


def translate(conn: sqlite3.Connection, lines: list[str], lang: str) -> list[str]:
    """Tool and autopilot messages are English (Q18); show them in the person's language when a model answers."""
    if lang == "en" or not lines or not model_ready(conn):
        return lines
    try:
        out = _json("main", prompt("translate", lang_name=LANG_NAMES.get(lang, lang)), json.dumps(lines, ensure_ascii=False))
    except llm.LLMError:
        return lines
    got = out.get("lines")
    return got if isinstance(got, list) and len(got) == len(lines) and all(isinstance(x, str) for x in got) else lines


def _actor_text(actor: dict) -> str:
    """Name, id and role: the id tells two people with the same name apart (state marks the writer the same way)."""
    return f"{actor['name']} (id {actor['id']}), {actor['role']}"


# ---------------------------------------------------------------- the entry point
GREETINGS = {"hej", "hejka", "czesc", "siema", "hello", "hi", "hey", "dzien dobry", "dobry wieczor", "witam", "witaj",
             "dzieki", "dziekuje", "thanks", "thank you", "ok", "okay", "dobrze", "pryvit", "привіт", "дякую", "добрий день",
             "test", "ping", "halo", "hallo"}


_GREETINGS_FOLDED = {" ".join(re.findall(r"\w+", _fold(g))) for g in GREETINGS}


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text or "")


def small_talk(text: str) -> bool:
    """A greeting or thanks on its own: answered by code, never sent to the model as a command or a report."""
    t = " ".join(_words(_fold(text))).strip()
    return t in _GREETINGS_FOLDED          # an explicit list only: "tak" / "nie" must still reach the model


def _numbers_invented(summary: str, original: str) -> bool:
    """True when the model's summary contains a number the original text does not (an invented fact)."""
    have = set(re.findall(r"\d+", original or ""))
    return any(n not in have for n in re.findall(r"\d+", summary or ""))


def handle(conn: sqlite3.Connection, actor: dict, text: str, lang: str = "pl", force: bool = False,
           history: list[dict] | None = None) -> dict:
    """One message from the assistant box. Returns {kind, lines, ...}; 'confirm' when a big change needs force.
    history = this person's earlier exchanges ({text, lines}), oldest first; facts always come fresh from the database."""
    text = (text or "").strip()
    if not text:
        return {"kind": "unclear", "lines": []}
    if small_talk(text):
        return {"kind": "unclear", "lines": [_t(lang, "hello")]}
    if not model_ready(conn):
        return {"kind": "no_model", "lines": [_t(lang, "no_model")], "reason": llm.unavailable_reason("main")}
    system = prompt("router", actor=_actor_text(actor), context=context(conn), recipes=catalog("recipe"),
                    atomic=catalog("atomic"))
    try:
        r = _json("main", system, text, history)
    except llm.LLMError as e:
        return {"kind": "no_model", "lines": [_t(lang, "no_model")], "reason": str(e)[:200]}
    lang = r.get("lang") if r.get("lang") in LANG_NAMES else lang
    kind = r.get("kind") if r.get("kind") in KINDS else "unclear"
    with db.tx(conn):
        log(conn, actor, "assistant", f"Message ({lang}): {str(r.get('english') or text)[:300]} -> {kind}"
            + (f" {r.get('recipe')}" if kind == "goal" else ""), data={"model": r.get("_model")})
    base = {"kind": kind, "lang": lang, "english": r.get("english"), "model": r.get("_model")}
    if kind in ("unclear", "forbidden"):
        return {**base, "lines": [str(r.get("reply") or _t(lang, "unclear"))]}
    if kind == "question":
        return {**base, "lines": [answer(conn, text, lang, actor, history)]}
    if kind == "volunteer_report" and len(_words(text)) < 3:      # too little to be a field report: ask instead
        return {**base, "kind": "unclear", "lines": [_t(lang, "hello")]}
    if kind == "volunteer_report":
        iid = _member_incident(conn, actor["id"])
        if not iid:
            return {**base, "lines": [_t(lang, "no_incident")]}
        out = report(conn, actor, iid, text)
        return {**base, "lines": translate(conn, out["lines"], lang)}
    if kind == "big_goal":
        if actor["role"] != "supervisor":
            return {**base, "lines": [_t(lang, "only_supervisors")]}
        from . import planner
        out = planner.plan(conn, actor, text, r.get("english") or text, lang)
        return {**base, **out, "lines": translate(conn, out["lines"], lang)}
    return {**base, **run_goal(conn, actor, str(r.get("recipe") or ""), r.get("args") or {},
                               force or bool(r.get("force")), lang)}


def run_goal(conn: sqlite3.Connection, actor: dict, recipe: str, args: dict, force: bool, lang: str) -> dict:
    if recipe not in REGISTRY or REGISTRY[recipe].kind == "read":
        return {"kind": "unclear", "lines": [_t(lang, "unclear")]}
    if actor["role"] != "supervisor" and recipe not in VOLUNTEER_TOOLS:
        return {"kind": "forbidden", "lines": [_t(lang, "only_supervisors")]}
    try:
        resolved = resolve(conn, recipe, args)
    except Unclear as e:
        return {"kind": "unclear", "lines": translate(conn, [str(e)], lang)}
    fn = REGISTRY[recipe].fn
    if force and "force" in inspect.signature(fn).parameters:
        resolved["force"] = True
    try:
        out = execute(conn, actor, recipe, resolved)
    except BigChange as e:
        return {"kind": "confirm", "recipe": recipe, "args": resolved, "lines": translate(conn, [str(e)], lang)}
    except ToolError as e:
        return {"kind": "error", "lines": translate(conn, [str(e)], lang)}
    lines = out.get("done", []) + [f"⚠ {w}" for w in out.get("warnings", [])] + \
        [f"→ {s}" for s in out.get("suggestions", [])]
    return {"kind": "done", "recipe": recipe, "args": resolved, "lines": translate(conn, lines or ["OK"], lang)}


def execute(conn: sqlite3.Connection, actor: dict, name: str, args: dict) -> dict:
    """Recipes hold their own transaction; atomic tools get one here."""
    t = REGISTRY[name]
    if t.kind == "recipe":
        return t.fn(conn, actor, **args)
    with db.tx(conn):
        out = t.fn(conn, actor, **args)
    return {"done": [f"{name.replace('_', ' ')}: OK"], "warnings": (out or {}).get("warnings", [])
            if isinstance(out, dict) else []}


def _member_incident(conn, person_id: int) -> int | None:
    r = row(conn, "SELECT i.id FROM incidents i JOIN incident_members m ON m.incident_id = i.id "
                  "WHERE m.person_id = ? AND i.status = 'active' ORDER BY i.id DESC", (person_id,))
    if r:
        return r["id"]
    one = rows(conn, "SELECT id FROM incidents WHERE status = 'active'")
    return one[0]["id"] if len(one) == 1 else None


# ---------------------------------------------------------------- questions (P5)
def state(conn: sqlite3.Connection, me: dict | None = None) -> str:
    """A compact, factual snapshot the answer prompt may use (read tools, no writes). With `me`, that person's own
    entries are marked "(YOU)" by id, so the model says "you" to them and never mixes up two people of the same name."""
    mid = me["id"] if me else None
    nm = lambda p: p["name"] + (" (YOU)" if p["id"] == mid else "")
    out = [f"You are talking to: {me['name']} (id {me['id']}, {me['role']}), marked (YOU) below." if me else
           "Nobody in particular is asking."]
    for inc in rows(conn, "SELECT * FROM incidents WHERE status = 'active'"):
        out.append(f"Project {inc['name']} ({inc['type']}, {inc['location'] or '?'}); victims "
                   f"{json.dumps(info.victim_totals(conn, inc['id']))}")
        for t in rows(conn, "SELECT * FROM tasks WHERE incident_id = ? AND status != 'done'", (inc["id"],)):
            team = rows(conn, "SELECT p.id, p.name FROM assignments a JOIN people p ON p.id = a.person_id "
                              "WHERE a.task_id = ? AND a.ended_at IS NULL", (t["id"],))
            people = ", ".join(f"{nm(p)} {rules.fatigue(conn, p['id'])['pct']}%" for p in team) or "nobody"
            out.append(f"  task {t['title']} [{t['type']}, {t['status']}, needs {t['headcount']} x {t['skill'] or 'any'}"
                       f"{', until ' + t['expected_end'][11:16] + ' UTC' if t['expected_end'] else ''}]: {people}")
    free = rows(conn, "SELECT p.id, p.name, p.duty, (SELECT group_concat(skill, ', ') FROM person_skills s WHERE "
                      "s.person_id = p.id) AS skills FROM people p WHERE p.active = 1 AND p.role = 'volunteer' AND p.id "
                      "NOT IN (SELECT person_id FROM assignments WHERE ended_at IS NULL)")
    out.append("Not on a task: " + "; ".join(f"{nm(p)} ({p['duty']}, {p['skills'] or 'no skills'}, "
                                                f"{rules.fatigue(conn, p['id'])['pct']}%)" for p in free))
    low = rows(conn, "SELECT i.name, pl.name AS place, s.qty, i.min_level, i.unit FROM stock s JOIN items i ON "
                     "i.id = s.item_id JOIN places pl ON pl.id = s.place_id ORDER BY pl.name")
    out.append("Stock: " + "; ".join(f"{s['name']} at {s['place']} {s['qty']:g} {s['unit']}"
                                     + (" (BELOW MINIMUM)" if s["qty"] < s["min_level"] else "") for s in low))
    alerts = rows(conn, "SELECT level, text FROM alerts WHERE closed_at IS NULL ORDER BY id DESC LIMIT 10")
    out.append("Open alerts: " + ("; ".join(f"[{a['level']}] {a['text']}" for a in alerts) or "none"))
    n24 = conn.execute("SELECT COUNT(*) FROM shelters WHERE availability = 'Całodobowa'").fetchone()[0]
    nall = conn.execute("SELECT COUNT(*) FROM shelters").fetchone()[0]
    out.append(f"Official PSP refuge points in Poland: {nall} ({n24} open 24 h); a layer on the dashboard map.")
    for inc in rows(conn, "SELECT name, lat, lon FROM incidents WHERE status = 'active' AND lat IS NOT NULL"):
        near = db.nearest_shelters(conn, inc["lat"], inc["lon"])
        out.append(f"Nearest 24 h PSP refuge points to project {inc['name']}: " +
                   ("; ".join(f"{s['address']} ({s['km']} km)" for s in near) or "none within 30 km"))
    on = rows(conn, "SELECT id, name FROM people WHERE duty = 'on' AND active = 1")
    ranked = sorted(((rules.fatigue(conn, p["id"])["pct"], nm(p)) for p in on), reverse=True)
    out.append("On duty by fatigue, highest first: " + "; ".join(f"{n} {pct}%" for pct, n in ranked))
    pending = conn.execute("SELECT COUNT(*) FROM approvals WHERE status = 'pending'").fetchone()[0]
    out.append(f"Approvals waiting: {pending}. Mode: {approvals.autonomy(conn)}.")
    return "\n".join(out)


def answer(conn: sqlite3.Connection, question: str, lang: str, actor: dict | None = None,
           history: list[dict] | None = None) -> str:
    system = prompt("answer", lang_name=LANG_NAMES.get(lang, lang), now=clock.iso(clock.now()) + " UTC",
                    state=state(conn, actor))
    try:
        c = llm.chat("main", [{"role": "system", "content": system}, *_turns(history),
                              {"role": "user", "content": question}],
                     temperature=0.2, max_tokens=800)
    except llm.LLMError:
        return _t(lang, "no_model")
    return c.content.strip() or _t(lang, "no_model")


# ---------------------------------------------------------------- volunteer free-text reports (P6, TREE 5)
def report(conn: sqlite3.Connection, actor: dict, incident_id: int, text: str) -> dict:
    """Summary + importance: info -> project note; action -> note + item in Approvals; urgent -> note + critical
    alert (+ the suggestion in Approvals). Without a model the original text is kept as an info note."""
    inc = row(conn, "SELECT name FROM incidents WHERE id = ?", (incident_id,))
    summary, importance, action = text[:300], "info", ""
    if model_ready(conn) and len(_words(text)) >= 3:
        try:
            r = _json("main", prompt("report", incident=inc["name"] if inc else "?"), text)
            got = str(r.get("summary") or "")[:400]
            if got and not _numbers_invented(got, text):          # a summary with invented numbers is not used
                summary = got
                importance = r.get("importance") if r.get("importance") in ("info", "action", "urgent") else "info"
                action = str(r.get("suggested_action") or "")[:300]
                if _numbers_invented(action, text):
                    action = ""
        except llm.LLMError:
            pass
    lines = [f"Report saved ({importance}): {summary}"]
    with db.tx(conn):
        info.incident_note_add(conn, actor, incident_id, summary, importance, text)
        if importance == "urgent":
            info.alert_raise(conn, None, "critical", f"{actor['name']}: {summary}", incident_id)
            lines.append("Supervisors were alerted.")
        if importance in ("action", "urgent"):
            approvals.propose(conn, "", {"report": text, "summary": summary},
                              f"{actor['name']} reports: {summary}" + (f" Suggested: {action}" if action else ""),
                              kind="report", incident_id=incident_id)
            if importance == "action":
                lines.append("Sent to the supervisor.")
    return {"importance": importance, "summary": summary, "lines": lines}


# ---------------------------------------------------------------- the few fixed replies
_FIXED = {
    "no_model": ("Asystent jest teraz niedostępny (brak modelu). Użyj formularzy na stronach.",
                 "The assistant is unavailable right now (no model answers). Use the forms on the pages.",
                 "Асистент зараз недоступний (немає моделі). Скористайтеся формами на сторінках."),
    "hello": ("Cześć! Napisz polecenie, pytanie albo meldunek, np. „kto jest najbardziej zmęczony?”, „zwolnij Martę”, "
              "„w szkole kończy się woda”.",
              "Hi! Write a command, a question or a report, e.g. \"who is most tired?\", \"release Marta\", "
              "\"the school is running out of water\".",
              "Привіт! Напишіть команду, питання або донесення, напр. «хто найбільш втомлений?», «звільни Марту»."),
    "unclear": ("Nie rozumiem. Napisz, kogo lub co dotyczy polecenie.",
                "I did not understand. Say who or what the command is about.",
                "Я не зрозумів. Напишіть, кого або чого стосується команда."),
    "only_supervisors": ("Tylko koordynator może to zrobić.", "Only a supervisor can do this.",
                         "Це може зробити лише координатор."),
    "no_incident": ("Nie należysz do aktywnego projektu.", "You are not in an active project.",
                    "Ви не в активному проєкті."),
}


def _t(lang: str, key: str) -> str:
    return _FIXED[key][{"pl": 0, "en": 1, "uk": 2}.get(lang, 1)]
