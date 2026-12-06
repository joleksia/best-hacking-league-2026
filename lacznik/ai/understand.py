"""Understand: a message → a structured intent. The only step where a language model is needed.

    {"language": "pl", "kind": "act" | "ask" | "chat",
     "actions": [{"action": "create_person", "args": {"full_name": "Katarzyna Nowak", "skills": [...]}}],
     "ask": {"topics": ["fatigue"], "about": {"person": "Anna"}},
     "reply": "one sentence: what was understood"}

The model reads; it does not choose people, quantities or ids (those slots are filled by code).
Its output is validated against the catalog: unknown actions and slots are dropped and recorded.
Without a model (offline, no local model, rule mode) a deterministic parser understands the most
common commands, and anything it reads waits for a human to confirm.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field

from .. import config, db
from ..i18n import local
from . import llm
from .intents import Action, catalog, known_records, render_catalog

TOPICS = ("situation", "fatigue", "shifts", "people", "person", "tasks", "sites", "shelters", "stock", "forecast",
          "expiry", "assets", "reservations", "trainings", "certificates", "log", "incidents", "catalog")
ABOUT = ("person", "shift", "task", "site", "item", "incident")

SYSTEM = """You read messages sent to Łącznik, a crisis-coordination system used in Poland (shelters, volunteers,
supplies), and turn each message into JSON. You do NOT decide who does what or how much: the system's decision
models choose people, shifts, warehouses and quantities by fixed rules.

Answer with JSON only:
{{"language": "pl|en|uk|ru", "kind": "act|ask|chat",
  "actions": [{{"action": "<name from ACTIONS>", "args": {{"<slot>": <value>}}}}],
  "ask": {{"topics": ["<from TOPICS>"], "about": {{"person|shift|task|site|item|incident": "<label>"}}}},
  "reply": "<one short sentence in the user's language saying what you understood>"}}

Rules:
1. kind "act": the message asks for a change or reports a fact (someone arrived, a delivery came, a new incident).
   kind "ask": a question; give topics, no actions. kind "chat": greetings, thanks, small talk; reply only.
   A message can be "act" and also contain a question (fill both).
2. Only the actions the message asks for or reports. Never add extra steps.
3. Refer to existing records by copying their label from KNOWN RECORDS (e.g. "Anna Kowalska", "shift #12 Punkt
   medyczny — noc", "task #7 …"); translate the user's words to the listed label when they mean it. If a record is
   not listed, write the user's own words. Never invent ids, names or numbers.
4. Leave out every slot the message does not give. Slots marked * are chosen by the system when left out (for
   example the best eligible person for a shift); do not fill them yourself unless the message names them.
5. A person, shift or incident created by an earlier action of the same message is referred to by its name.
   Put the skills of a new person inside create_person.skills as [{{"skill": "<as said>", "level": 1-3}}].
6. Languages are codes: pl, en, uk, ru, de. "Interpreter for Ukrainian" = skill "interpreter" + language "uk".
7. Never put health data (blood type, allergies, illnesses) into args. Contact details only in create_person or
   update_person.
8. A NEW incident (fire, collapse, flood, evacuation, missing people) at a place that is not an active incident is ONE
   open_incident action with everything in it (volunteers_needed, supplies with quantities, people_affected,
   missing_unconfirmed). More people for an incident that is already active: call_out_volunteers with its incident.
9. "Fix the shifts", "fill the gaps", "who should replace the tired people" = staffing_review or fill_shifts.
   Tasks, shifts and call-outs: write WHERE it happens into place (create_task, create_shift) or location
   (call_out_volunteers), as the user said it. The system files the work under the incident at that place and
   opens a new incident for a place that has none — do not decide that yourself.
10. CONVERSATION SO FAR is this chat's memory. Use it for "him", "her", "them", "it", "that training", "the same",
   "again", "also": write the real names it refers to. If the message answers a question the assistant asked there
   (e.g. which Anna, a missing time), repeat the action that question was about with the detail filled in. Do not
   repeat steps that already ran (executed); a step that waits for approval needs no new action.
11. A reply that accepts or declines what the assistant just suggested or asked (yes, tak, ok, zrób to, zgoda,
   no, nie, anuluj) is the action confirm with answer yes or no — nothing else.

ACTIONS (slot? = optional, slot* = the system chooses when left out):
{actions}

TOPICS: {topics}

KNOWN RECORDS:
{records}

CONVERSATION SO FAR (oldest first):
{memory}

Now: {now} ({tz}). Current incident: {project}. User: {user} ({role})."""


@dataclass
class Intent:
    language: str | None
    kind: str
    actions: list[dict] = field(default_factory=list)       # [{"action": name, "args": {...}}]
    topics: list[str] = field(default_factory=list)
    about: dict = field(default_factory=dict)
    reply: str = ""
    method: str = "model"                                    # model | parser
    model: str | None = None
    dropped: list[str] = field(default_factory=list)

    def brief(self) -> dict:
        return {"language": self.language, "kind": self.kind, "actions": self.actions, "topics": self.topics,
                "about": self.about, "reply": self.reply, "method": self.method, "dropped": self.dropped}


def validate(data: dict, cat: dict[str, Action], method: str = "model", model: str | None = None) -> Intent:
    lang = data.get("language") if data.get("language") in config.LANGS else None
    kind = data.get("kind") if data.get("kind") in ("act", "ask", "chat") else "ask"
    dropped: list[str] = []
    actions = []
    for a in data.get("actions") or []:
        if not isinstance(a, dict):
            continue
        name = str(a.get("action") or a.get("name") or "")
        spec = cat.get(name)
        if not spec:
            dropped.append(f"unknown action {name!r}")
            continue
        args = {}
        raw = a.get("args") if isinstance(a.get("args"), dict) else {k: v for k, v in a.items() if k not in ("action", "name")}
        for k, v in raw.items():
            if v in (None, "", [], "null", "none", "None"):
                continue
            slot = spec.slot(k) or next((s for s in spec.slots if s.param == k), None)
            if slot is None:
                dropped.append(f"{name}: unknown slot {k!r}")
                continue
            if slot.name != k and slot.etype and isinstance(v, int):
                v = f"#{v}"          # a model that wrote person_id=12 anyway: an id the resolver must confirm
            args[slot.name] = v
        actions.append({"action": name, "args": args})
    ask = data.get("ask") or {}
    topics = [x for x in (ask.get("topics") or []) if x in TOPICS]
    about = {k: v for k, v in (ask.get("about") or {}).items() if k in ABOUT and v}
    if actions and kind == "ask":
        kind = "act"
    if kind == "act" and not actions:
        kind = "ask" if topics else kind
    return Intent(lang, kind, actions, topics, about, str(data.get("reply") or "")[:400], method, model, dropped)


def render_memory(mem: list[dict], prior: list[dict] | None) -> str:
    if mem:
        out = []
        for m in mem:
            out.append(f"- user: {m.get('user', '')}")
            if m.get("understood"):
                out.append("  understood: " + "; ".join(m["understood"]))
            if m.get("asked_about"):
                out.append("  question about: " + str(m["asked_about"]))
            if m.get("results"):
                out.append("  steps: " + "; ".join(m["results"]))
            if m.get("questions"):
                out.append("  assistant asked / noted: " + " ".join(m["questions"]))
            if not m.get("results") and m.get("answer"):
                out.append("  assistant answered: " + m["answer"][:300])
        return "\n".join(out)
    if prior:     # chats from before the memory existed: the plain messages
        return "\n".join(f"- {m['role']}: {m['content'][:800]}" for m in prior[-6:])
    return "(new conversation)"


def with_model(conn: sqlite3.Connection, request: str, actor: dict, project_id: int | None,
               prior: list[dict] | None = None, mem: list[dict] | None = None) -> Intent:
    """One structured-output call. Raises llm.LLMError / AllModelsDown when no model answers."""
    cat = catalog(actor)
    project = db.row(conn, "SELECT id, name FROM projects WHERE id = ?", (project_id,)) if project_id else None
    system = SYSTEM.format(actions=render_catalog(cat), topics=", ".join(TOPICS),
                           records=known_records(conn, project_id, request + " " + " ".join(
                               m.get("user", "") for m in (mem or [])[-2:])),
                           memory=render_memory(mem or [], prior),
                           now=local(db.utcnow(), "%Y-%m-%d %H:%M"), tz=config.TIMEZONE,
                           project=f"#{project['id']} {project['name']}" if project else "none",
                           user=actor.get("full_name"), role=actor.get("role"))
    c = llm.chat("planner", [{"role": "system", "content": system}, {"role": "user", "content": request[:4000]}],
                 json_mode=True, temperature=0.0, max_tokens=2500)
    data = llm.extract_json(c.content)
    if not isinstance(data, dict):
        raise llm.LLMError(f"no JSON intent in the model's answer: {str(c.content)[:200]}")
    return validate(data, cat, "model", c.model)


# ---------------------------------------------------------------- parser (no model)
_Q_WORDS = ("kto", "ile", "jaki", "jaka", "jakie", "gdzie", "kiedy", "czy", "co ", "status", "who", "how many",
            "what", "where", "when", "which", "is there", "are there", "хто", "скільки", "де", "кто", "сколько", "где")
_TOPIC_WORDS = {
    "fatigue": ("zmęcz", "fatigue", "tired", "втом", "устал"), "shifts": ("dyżur", "grafik", "shift", "черг", "смен"),
    "stock": ("zapas", "magazyn", "stock", "water", "wod", "запас", "склад"), "tasks": ("zadani", "task", "завдан", "задач"),
    "sites": ("schron", "miejsc", "shelter", "site", "укрит", "убежищ"), "trainings": ("szkolen", "training", "навч", "обуч"),
    "assets": ("agregat", "generator", "paliw", "fuel"), "expiry": ("termin", "expir", "przetermin"),
    "log": ("dziennik", "log", "co się stało", "what happened"), "incidents": ("incydent", "incident", "projekt"),
}
_INCIDENT = ("pożar", "pozar", "ogień", "zawal", "zawał", "gruz", "ewakuac", "powód", "zaginion", "fire", "collapse",
             "rubble", "evacuat", "flood", "missing", "пожеж", "пожар", "завал", "евакуац", "эвакуац")
_NAME = r"([A-ZĄĆĘŁŃÓŚŹŻА-ЯІЇЄҐ][\wąćęłńóśźżа-яіїєґ'’-]+(?:\s+[A-ZĄĆĘŁŃÓŚŹŻА-ЯІЇЄҐ][\wąćęłńóśźżа-яіїєґ'’-]+)?)"


def detect_language(text: str, default: str) -> str:
    if re.search(r"[а-яіїєґ]", text.lower()):
        return "uk" if re.search(r"[іїєґ]", text.lower()) else "ru"
    if re.search(r"[ąćęłńóśźż]", text.lower()) or re.search(r"\b(jest|się|nie|dla|potrzeb|proszę|dyżur)\b", text.lower()):
        return "pl"
    if re.search(r"\b(the|we|need|please|who|what|is|are|shift|people)\b", text.lower()):
        return "en"
    return default


def with_parser(text: str, actor: dict, default_lang: str) -> Intent:
    """Fixed patterns for the commands people use most. Conservative: when in doubt it asks."""
    acts: list[dict] = []
    low = text.lower()
    sup = actor.get("role") == "supervisor"
    if sup and re.fullmatch(r"\W*(tak|yes|ok|okej|okay|dobrze|zgoda|zatwierdź|zatwierdzam|zrób to|do it|так|да)\W*.{0,20}", low):
        return Intent(detect_language(text, default_lang), "act", [{"action": "confirm", "args": {"answer": "yes"}}],
                      method="parser")
    if sup and re.fullmatch(r"\W*(nie|no|anuluj|cancel|odrzuć|ні|нет)\W*.{0,20}", low):
        return Intent(detect_language(text, default_lang), "act", [{"action": "confirm", "args": {"answer": "no"}}],
                      method="parser")
    for clause in re.split(r"[.;\n]+|,\s+(?=[A-ZĄĆĘŁŃÓŚŹŻ])", text):
        c = clause.strip()
        cl = c.lower()
        if not c:
            continue
        m = re.search(r"(?:zamień|zastąp|replace|swap)\s+" + _NAME + r"\s+(?:na|with|by|przez|z)\s+" + _NAME, c, re.I)
        if m and sup:
            acts.append({"action": "swap_shift", "args": {"from_person": m.group(1), "to_person": m.group(2)}})
            continue
        m = re.search(r"(?:zwolnij|zdejmij|odeślij do domu|release|relieve|take off|send home)\s+" + _NAME, c, re.I)
        if m and sup:
            acts.append({"action": "relieve_person", "args": {"person": m.group(1)}})
            continue
        m = re.search(r"(?:zastąp|replace|znajdź zastępstwo (?:za|dla)|find a replacement for)\s+" + _NAME, c, re.I)
        if m and sup:
            acts.append({"action": "swap_shift", "args": {"from_person": m.group(1)}})
            continue
        for words, action in ((r"nie przyszedł|nie przyszła|nie dotarł|nie dotarła|no[- ]show|did(?: not|n't) (?:show|come)",
                               "no_show"),
                              (r"poszedł do domu|poszła do domu|wyszedł|wyszła|went home|has left|checked out", "check_out"),
                              (r"przyszedł|przyszła|dotarł|dotarła|jest na miejscu|arrived|checked in|is here", "check_in")):
            m = re.search(_NAME + r"\s+(?:" + words + r")", c)
            if m and sup:
                acts.append({"action": "record_attendance", "args": {"person": m.group(1), "action": action}})
                break
        else:
            if sup and re.search(r"(popraw|napraw|uzupełnij|wypełnij|fix|fill|sort out)\w*\s+.*(dyżur|grafik|shift|gap|luk)", cl):
                acts.append({"action": "fill_shifts" if re.search(r"uzupełnij|wypełnij|fill|luk|gap", cl)
                             else "staffing_review", "args": {}})
            elif sup and re.search(r"(sprawdź|zarezerwuj|uzupełnij|check|reserve|top up).*(zapas|wod|supplies|stock|water)", cl):
                acts.append({"action": "supply_review", "args": {}})
    if not acts and any(w in low for w in _INCIDENT):
        n = re.search(r"(\d+)\s*(?:wolontariusz|volunteer|osób|people|ludzi|волонт)", low)
        place = re.search(r"\b(?:przy|na|w|we|at|near|on)\s+((?:ul\.\s*)?[A-ZĄĆĘŁŃÓŚŹŻ0-9][\w .\-ąćęłńóśźż]{2,40})", text)
        acts.append({"action": "open_incident", "args": {
            "name": text.strip()[:60], "location": place.group(1).strip() if place else "",
            "description": text.strip()[:600] + " (z wiadomości, bez modelu — do sprawdzenia)", "severity": 4,
            "volunteers_needed": min(int(n.group(1)), 50) if n else 0}})
    topics = [k for k, words in _TOPIC_WORDS.items() if any(w in low for w in words)]
    is_q = "?" in text or any(low.startswith(w) or f" {w}" in low[:30] for w in _Q_WORDS)
    kind = "act" if acts else ("ask" if is_q or topics else "ask")
    if not acts and not topics:
        topics = ["situation"]
    return Intent(detect_language(text, default_lang), kind, acts, topics, {}, "", "parser", None,
                  [] if acts or is_q or topics else ["parser understood no command"])

