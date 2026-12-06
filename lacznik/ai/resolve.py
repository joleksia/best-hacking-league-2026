"""Entity resolution: the names a person (or the language model) used → records in the database.

The language model never hands the system an id it made up. It copies a label from the list of
known records or repeats the words the user said; this module finds the record:

- names are folded (case, Polish diacritics, Cyrillic transliterated, w→v) so "Ołeh Kowalenko",
  "oleh kowalenko" and "Олег Коваленко" are the same person;
- Polish inflection is tolerated ("Annę", "Tomasza", "Iryny" match Anna, Tomasz, Iryna);
- "#12" or "shift #12 …" is an id, but only if it exists and its label agrees with the words;
- skills and items also match aliases in pl/en/uk/ru ("first aid", "перша допомога", "water");
- a record created earlier in the same plan (a new person, shift, incident) can be referred to by
  name: the result is a reference to that plan step, filled in when the step has run.

The result is never a guess: one clear match, or "ambiguous" with the candidates (the assistant
asks), or "none" (the assistant says it found nothing).
"""
from __future__ import annotations

import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

from .. import db

ACCEPT = 0.74      # minimum score of a match
MARGIN = 0.08      # the best match must beat the second one by this much

_CYR = {"а": "a", "б": "b", "в": "v", "г": "h", "ґ": "g", "д": "d", "е": "e", "є": "je", "ж": "z", "з": "z",
        "и": "y", "і": "i", "ї": "ji", "й": "j", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p",
        "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "ch", "ц": "c", "ч": "cz", "ш": "sz",
        "щ": "szcz", "ь": "", "ю": "ju", "я": "ja", "ы": "y", "э": "e", "ё": "jo", "ъ": "", "'": "", "’": ""}

SKILL_ALIASES = {
    "first_aid": ["pierwsza pomoc", "first aid", "ratownik", "medic", "kpp", "перша допомога", "первая помощь"],
    "driving_b": ["prawo jazdy b", "kierowca", "driver", "driving licence", "driving license", "водій", "водитель"],
    "driving_c": ["prawo jazdy c", "ciężarówka", "truck driver", "lorry"],
    "generator": ["agregat", "generator", "генератор"],
    "psych": ["psycholog", "wsparcie psychologiczne", "psychological support", "psychologist", "психолог"],
    "sandbags": ["worki z piaskiem", "sandbags", "sandbagging", "umacnianie wałów", "flood defence", "мішки з піском"],
    "digging": ["kopanie", "digging", "prace ziemne", "earthworks", "копання", "копать"],
    "radio": ["radio", "łączność", "radiooperator", "radio operator", "рація", "рация"],
    "interpreter_uk": ["tłumacz", "tłumaczka", "tłumaczenie", "interpreter", "translator", "перекладач",
                       "переводчик", "tłumacz ukraińskiego", "ukrainian interpreter"],
    "interpreter_en": ["tłumacz", "tłumaczka", "interpreter", "translator", "tłumacz angielskiego", "english interpreter"],
    "interpreter_ru": ["tłumacz", "tłumaczka", "interpreter", "translator", "tłumacz rosyjskiego", "russian interpreter",
                       "переводчик"],
    "interpreter_de": ["tłumacz", "tłumaczka", "interpreter", "translator", "tłumacz niemieckiego", "german interpreter"],
    "cooking": ["gotowanie", "kucharz", "kuchnia", "cooking", "cook", "кухар", "повар"],
    "registration": ["rejestracja", "registration", "реєстрація", "регистрация"],
}

ITEM_ALIASES = {
    "water": ["water", "woda", "вода", "drinking water"],
    "food": ["food", "jedzenie", "żywność", "racje", "rations", "їжа", "еда"],
    "fuel": ["fuel", "diesel", "paliwo", "ropa", "olej napędowy", "пальне", "топливо"],
    "hygiene": ["hygiene kits", "środki higieniczne", "higiena"],
    "medical": ["first aid kits", "apteczka", "apteczki", "medical kits", "аптечка"],
}


def fold(text: Any) -> str:
    s = str(text or "").lower()
    s = "".join(_CYR.get(ch, ch) for ch in s)
    s = s.replace("ł", "l")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.replace("w", "v")
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _tok_sim(a: str, b: str) -> float:
    if a == b:
        return 1.0
    if a.isdigit() or b.isdigit():
        return 0.0
    cp = 0
    for x, y in zip(a, b):
        if x != y:
            break
        cp += 1
    ratio = SequenceMatcher(None, a, b).ratio()
    # Polish endings: the same stem, only the ending changed ("anne"/"anna", "tomasza"/"tomasz", "iryny"/"iryna"),
    # but not two different names that share a beginning ("marek"/"maria")
    short, long_ = min(len(a), len(b)), max(len(a), len(b))
    stem = (cp / long_ + 0.2) if cp >= 3 and cp >= short - 1 and long_ - cp <= 3 else 0.0
    return min(max(ratio, stem), 0.95)


def name_score(mention: str, label: str) -> float:
    """How well the words of `mention` match `label` (0..1). Every mention word must find a label word."""
    m, c = fold(mention).split(), fold(label).split()
    if not m or not c:
        return 0.0
    if " ".join(m) == " ".join(c):
        return 1.0
    used: set[int] = set()
    total = 0.0
    for w in m:
        best, bj = 0.0, None
        for j, x in enumerate(c):
            if j in used:
                continue
            s = _tok_sim(w, x)
            if s > best:
                best, bj = s, j
        if bj is not None and best >= 0.6:
            used.add(bj)
        total += best
    score = total / len(m)
    # a phrase found inside a long title ("medyczny noc" in "Punkt medyczny — noc") is a good match
    if len(m) >= 2 and " ".join(m) in " ".join(c):
        score = max(score, 0.9)
    return round(score, 3)


@dataclass
class Match:
    status: str                      # ok | ambiguous | none
    etype: str
    mention: Any
    value: Any = None                # id, code, "warehouse:3", or {"$ref": step, ...}
    label: str = ""
    score: float = 0.0
    candidates: list[dict] = field(default_factory=list)

    def brief(self) -> dict:
        return {"etype": self.etype, "mention": self.mention, "status": self.status, "value": self.value,
                "label": self.label, "score": self.score, "candidates": self.candidates[:4]}


@dataclass
class Pending:
    """A record that an earlier step of the same plan will create."""
    etype: str
    label: str
    step: int
    field: str


# ---------------------------------------------------------------- candidate records per entity type
def _records(conn: sqlite3.Connection, etype: str, project_id: int | None) -> list[dict]:
    if etype == "person":
        return db.rows(conn, "SELECT id, full_name AS label, role, languages FROM people WHERE active = 1")
    if etype == "task":
        return db.rows(conn, """SELECT id, title AS label, project_id FROM tasks
                                WHERE status NOT IN ('done','cancelled') ORDER BY id DESC LIMIT 400""")
    if etype == "shift":
        return db.rows(conn, """SELECT s.id, s.title || COALESCE(' — ' || si.name, '') AS label, s.project_id,
                                s.starts_at FROM shifts s LEFT JOIN sites si ON si.id = s.site_id
                                WHERE s.ends_at > ? ORDER BY s.starts_at LIMIT 400""", (db.ts(),))
    if etype == "site":
        return db.rows(conn, "SELECT id, name AS label, project_id FROM sites WHERE status != 'closed'")
    if etype == "warehouse":
        return db.rows(conn, "SELECT id, name AS label FROM warehouses")
    if etype == "item":
        rows = db.rows(conn, "SELECT id, name AS label, category FROM items")
        for r in rows:
            r["aliases"] = ITEM_ALIASES.get(r["category"], []) + [r["category"]]
        return rows
    if etype == "project":
        return db.rows(conn, "SELECT id, name AS label, area FROM projects WHERE status = 'active'")
    if etype == "training":
        return db.rows(conn, "SELECT id, title AS label FROM trainings WHERE status = 'planned' ORDER BY starts_at")
    if etype == "asset":
        return db.rows(conn, "SELECT id, name AS label, kind FROM assets")
    if etype == "team":
        return db.rows(conn, "SELECT id, name AS label FROM teams")
    if etype == "skill":
        rows = db.rows(conn, "SELECT id, code, name AS label FROM skills")
        for r in rows:
            r["aliases"] = SKILL_ALIASES.get(r["code"], []) + [r["code"].replace("_", " ")]
        return rows
    if etype == "location":
        out = [{"id": f"warehouse:{w['id']}", "label": w["label"]} for w in _records(conn, "warehouse", project_id)]
        out += [{"id": f"site:{s['id']}", "label": s["label"]} for s in _records(conn, "site", project_id)]
        return out
    if etype == "reservation":
        return db.rows(conn, """SELECT r.id, i.name || ' → ' || COALESCE(s.name, '?') AS label FROM reservations r
                                JOIN items i ON i.id = r.item_id LEFT JOIN sites s ON s.id = r.site_id
                                WHERE r.status = 'active'""")
    if etype == "lot":
        return db.rows(conn, """SELECT l.id, i.name || COALESCE(' ' || l.lot_code, '') || ' (' || l.expires_on || ')'
                                AS label FROM stock_lots l JOIN items i ON i.id = l.item_id WHERE l.qty > 0""")
    if etype == "certificate":
        return db.rows(conn, """SELECT c.id, p.full_name || ' — ' || c.name AS label FROM certificates c
                                JOIN people p ON p.id = c.person_id WHERE c.status = 'pending'""")
    return []


def _value(etype: str, rec: dict) -> Any:
    return rec["code"] if etype == "skill" else rec["id"]


def _by_id(conn: sqlite3.Connection, etype: str, rid: int, project_id: int | None) -> dict | None:
    key = f"warehouse:{rid}" if etype == "location" else rid
    for r in _records(conn, etype, project_id):
        if r["id"] == key or (etype == "location" and r["id"] == f"site:{rid}"):
            return r
    if etype in ("task", "shift", "training"):   # closed or past records can still be named by id
        table = {"task": "tasks", "shift": "shifts", "training": "trainings"}[etype]
        return db.row(conn, f"SELECT id, title AS label FROM {table} WHERE id = ?", (rid,))
    return None


def match(conn: sqlite3.Connection, etype: str, mention: Any, *, project_id: int | None = None,
          pending: list[Pending] | None = None, actor: dict | None = None,
          languages: list[str] | None = None) -> Match:
    """Resolve one mention of an entity type."""
    if mention is None or mention == "" or mention == []:
        return Match("none", etype, mention)
    if isinstance(mention, dict) and "$ref" in mention:
        return Match("ok", etype, mention, value=mention, label=str(mention.get("label", "")), score=1.0)
    text = str(mention).strip()
    low = fold(text)
    if etype == "person" and actor and actor.get("id") and low in ("me", "ja", "mnie", "myself", "ja sam", "ja sama"):
        return Match("ok", etype, mention, value=actor["id"], label=actor.get("full_name", ""), score=1.0)
    if etype == "location":
        m = re.fullmatch(r"(warehouse|site):(\d+)", text)
        if m:
            rec = next((r for r in _records(conn, "location", project_id) if r["id"] == text), None)
            return Match("ok", etype, mention, value=text, label=rec["label"], score=1.0) if rec else \
                Match("none", etype, mention)
    # 1) an id: "#12", "12" or "shift #12 Punkt medyczny"
    idm = re.search(r"#\s*(\d+)", text) or (re.fullmatch(r"\d+", text) and re.match(r"(\d+)", text))
    rest = re.sub(r"#\s*\d+", " ", text)
    rest = re.sub(r"\b(shift|dyżur|task|zadanie|person|osoba|site|incident|project|projekt|lot|asset)\b", " ", rest,
                  flags=re.I).strip(" -—:()")
    if idm and etype != "skill":
        rec = _by_id(conn, etype, int(idm.group(1)), project_id)
        if rec and (not fold(rest) or name_score(rest, rec["label"]) >= 0.5):
            return Match("ok", etype, mention, value=_value(etype, rec), label=rec["label"], score=1.0)
        if not fold(rest):
            return Match("none", etype, mention)
        text = rest            # the id was wrong or made up: fall back to the words, never to the number
    # 2) names, with aliases for skills and items, and records created earlier in this plan
    scored: list[tuple[float, dict, Any]] = []
    for rec in _records(conn, etype, project_id):
        s = name_score(text, rec["label"])
        if etype == "skill":
            s = max(s, 1.0 if fold(text) == fold(rec["code"]) else 0.0)
        for al in rec.get("aliases", []):
            s = max(s, name_score(text, al) - 0.02)
        if etype == "project" and rec.get("area"):
            s = max(s, name_score(text, rec["area"]) - 0.02)
        if s >= ACCEPT - 0.15:
            scored.append((s, rec, _value(etype, rec)))
    for p in pending or []:
        if p.etype == etype:
            s = name_score(text, p.label)
            if s >= ACCEPT - 0.15:
                scored.append((s + 0.01, {"id": None, "label": p.label},
                               {"$ref": p.step, "field": p.field, "label": p.label}))
    scored.sort(key=lambda x: -x[0])
    if etype == "skill" and languages and len(scored) > 1:
        # "interpreter" + languages: prefer the interpreter skill for a language the person speaks
        langs = {x.strip() for x in languages}
        scored.sort(key=lambda x: (-(x[0] + (0.05 if str(x[2]).rsplit("_", 1)[-1] in langs else 0))))
    cands = [{"value": v, "label": r["label"], "score": round(s, 2)} for s, r, v in scored[:5]]
    if not scored or scored[0][0] < ACCEPT:
        return Match("none", etype, mention, candidates=cands)
    best = scored[0]
    if len(scored) > 1 and scored[1][0] >= ACCEPT and best[0] - scored[1][0] < MARGIN and best[2] != scored[1][2]:
        return Match("ambiguous", etype, mention, candidates=cands)
    return Match("ok", etype, mention, value=best[2], label=best[1]["label"], score=round(best[0], 3),
                 candidates=cands)


def interpreter_gap(conn: sqlite3.Connection, languages: list[str]) -> list[str]:
    """Languages someone interprets for which the catalog has no interpreter skill (e.g. only interpreter_uk)."""
    codes = {r["code"] for r in db.rows(conn, "SELECT code FROM skills WHERE code LIKE 'interpreter_%'")}
    return [lang for lang in languages if lang != "pl" and f"interpreter_{lang}" not in codes]


_INTERPRETER_WORDS = {"interpreter", "interpreters", "translator", "translators", "tlumacz", "tlumacza", "tlumaczka",
                      "tlumaczki", "tlumaczenie", "tlumaczy", "perekladacz", "perevodczik", "perekladach"}
_LANG_WORDS = {"uk": ("ukrain", "ukrai", "ukr"), "en": ("engl", "angiel", "angl"), "ru": ("russ", "rosyj", "rus"),
               "de": ("germ", "niemie", "deutsch")}


def interpreter_codes(conn: sqlite3.Connection, mention: Any, languages: list[str] | None) -> list[str] | None:
    """Interpreting is a skill per language pair (interpreter_uk, interpreter_en …). "Interpreter" alone means
    every language the person speaks besides Polish; "Ukrainian interpreter" means that one. None = the mention
    is not about interpreting."""
    words = fold(mention).split()
    if not any(w in _INTERPRETER_WORDS or w.startswith(("tlumacz", "interpret", "translat")) for w in words):
        return None
    named = [code for code, stems in _LANG_WORDS.items() if any(w.startswith(stems) for w in words)]
    wanted = named or [x for x in (languages or []) if x != "pl"]
    have = {r["code"] for r in db.rows(conn, "SELECT code FROM skills WHERE code LIKE 'interpreter_%'")}
    return [f"interpreter_{x}" for x in wanted if f"interpreter_{x}" in have]

