"""The action catalog the language model fills in, derived from the tool registry.

The model is never shown an id slot. Each write tool becomes an *action* whose entity
parameters are *name slots*: `person_id` → `person`, `shift_id` → `shift`, `skill_code` →
`skill`, `person_ids` → `people`, `location` (stock) → a warehouse or site name, and so on.
Code resolves the names (resolve.py). Slots marked * may be left out: a decision model fills
them (decide.py): the best eligible person, the person's current shift, the warehouse with stock,
the quantity for 24 hours. `reason` is never asked from the model: code writes it from the
decision.

Macro actions have no single tool: `fill_shifts` (optimal assignment of every missing place),
`staffing_review` (the fatigue decision tree), `supply_review` (supplies below 24 h).
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field

from .. import db
from ..services import people as ppl
from .resolve import fold, name_score
from .tools import REGISTRY

ENTITY_PARAMS = {
    "person_id": "person", "from_person_id": "person", "to_person_id": "person", "replacement_person_id": "person",
    "instructor_id": "person", "manager_id": "person", "person_ids": "person[]", "supervisor_ids": "person[]",
    "task_id": "task", "shift_id": "shift", "site_id": "site", "near_site_id": "site", "item_id": "item",
    "warehouse_id": "warehouse", "project_id": "project", "training_id": "training", "asset_id": "asset",
    "team_id": "team", "reservation_id": "reservation", "lot_id": "lot", "certificate_id": "certificate",
    "skill_code": "skill", "required_skill": "skill",
}
SLOT_NAME = {"person_ids": "people", "supervisor_ids": "supervisors", "skill_code": "skill", "required_skill": "skill",
             "replacement_person_id": "replacement", "near_site_id": "near_site", "project_id": "incident",
             "team": "team"}
LOCATION_TOOLS = {"receive_stock", "transfer_stock", "update_asset"}
LOCATION_PARAMS = {"location", "from_location", "to_location"}
HIDDEN = {"reason"}
PLACE_SLOT = {"create_task", "create_shift"}            # extra slot "place" (call_out_volunteers has "location")
PLACE_ACTIONS = {"create_task", "create_shift", "call_out_volunteers"}

# slots a decision model may fill when the message does not name them
DECIDABLE = {("assign_shift", "person_id"), ("assign_task", "person_id"), ("swap_shift", "to_person_id"),
             ("swap_shift", "shift_id"), ("relieve_person", "replacement_person_id"), ("unassign_shift", "shift_id"),
             ("reserve_stock", "warehouse_id"), ("reserve_stock", "qty"), ("reserve_stock", "priority")}


@dataclass
class Slot:
    name: str          # what the model writes
    param: str         # the tool parameter
    etype: str | None  # entity type (resolved by name) or None for a plain value
    required: bool
    decidable: bool
    spec: dict

    def render(self) -> str:
        s = self.name + ("" if self.required and not self.decidable else "?") + ("*" if self.decidable else "")
        if self.spec.get("enum"):
            s += "=" + "|".join(self.spec["enum"])
        elif self.etype == "skill[]":
            s += "=[{skill, level}]"
        elif self.etype and self.etype.endswith("[]"):
            s += "=[names]"
        elif self.etype:
            s += "=name"
        elif self.spec.get("type") in ("integer", "number"):
            s += "=N"
        elif self.spec.get("type") == "boolean":
            s += "=true|false"
        elif self.spec.get("type") == "array":
            s += "=[text]"
        return s


@dataclass
class Action:
    name: str
    tool: str | None
    description: str
    slots: list[Slot] = field(default_factory=list)
    on_behalf: bool = False

    def slot(self, name: str) -> Slot | None:
        return next((s for s in self.slots if s.name == name), None)

    def render(self) -> str:
        return f"- {self.name}({', '.join(s.render() for s in self.slots)}): {self.description}"


MACROS = {
    "fill_shifts": Action("fill_shifts", None, "fill the missing places of a shift (or of every short shift if no "
                          "shift is named) with the best eligible volunteers; the system chooses who",
                          [Slot("shift", "shift_id", "shift", False, False, {})]),
    "staffing_review": Action("staffing_review", None, "fix fatigue-limit problems and short shifts by the staffing "
                              "decision tree (relieve, swap, fill, ask for volunteers); the system chooses who"),
    "supply_review": Action("supply_review", None, "reserve life-critical supplies for sites that have less than "
                            "24 hours left; the system chooses quantities and warehouses"),
    "confirm": Action("confirm", None, "the user accepts (yes) or declines (no) what the assistant just suggested or "
                      "asked to approve in this chat",
                      [Slot("answer", "answer", None, True, False, {"type": "string", "enum": ["yes", "no"]})]),
}


def _slot_name(tool: str, param: str) -> str:
    if param in SLOT_NAME:
        return SLOT_NAME[param]
    if param.endswith("_id"):
        return param[:-3]
    return param


def _describe(tool) -> str:
    """The tool's description without the agent-era wording: first sentence, no hints about ids."""
    d = tool.description
    for p in ("PROPOSE ", "PROPOSE: "):
        if d.startswith(p):
            d = d[len(p):]
    d = re.sub(r"\s*\([^)]*\b(ids?|list_\w+|task_candidates|shift_candidates)\b[^)]*\)", "", d)
    m = re.search(r"(?<!e\.g)(?<!i\.e)\.(\s|$)", d)
    return (d[:m.start()] if m else d)[:200]


def catalog(actor: dict) -> dict[str, Action]:
    out: dict[str, Action] = {}
    sup = ppl.is_supervisor(actor)
    for tl in REGISTRY.values():
        if tl.kind != "write" or (tl.min_role == "supervisor" and not sup):
            continue
        slots = []
        for param, spec in tl.params.items():
            if param in HIDDEN:
                continue
            etype = ENTITY_PARAMS.get(param)
            if tl.name in LOCATION_TOOLS and param in LOCATION_PARAMS:
                etype = "location"
            if tl.name == "create_person" and param == "team":
                etype = "team"
            if tl.name == "create_person" and param == "skills":
                etype = "skill[]"
            slots.append(Slot(_slot_name(tl.name, param), param, etype, param in tl.required,
                              (tl.name, param) in DECIDABLE, spec))
        if tl.name in PLACE_SLOT:   # where it happens: code files it under that place's incident (or opens one)
            slots.append(Slot("place", "_place", None, False, False,
                              {"type": "string", "description": "street, building or area, as the user said it"}))
        out[tl.name] = Action(tl.name, tl.name, _describe(tl), slots, tl.on_behalf)
    if sup:
        out.update(MACROS)
    return out


def render_catalog(cat: dict[str, Action]) -> str:
    return "\n".join(a.render() for a in cat.values())


# ---------------------------------------------------------------- known records shown to the model
def known_records(conn: sqlite3.Connection, project_id: int | None, text: str, limit_people: int = 60) -> str:
    """A compact index of what exists, so the model copies real labels instead of inventing them.
    People: everyone whose name resembles a word of the message first, then supervisors, then the rest."""
    words = [w for w in fold(text).split() if len(w) >= 3]
    people = db.rows(conn, "SELECT id, full_name, role, languages FROM people WHERE active = 1 ORDER BY role, full_name")

    def rel(p: dict) -> float:
        return max((name_score(w, p["full_name"]) for w in words), default=0.0)
    people.sort(key=lambda p: (-(rel(p) >= 0.74), p["role"] != "supervisor", p["full_name"]))
    lines = ["people: " + "; ".join(f"{p['full_name']} ({p['role'][0]}, {p['languages']})" for p in people[:limit_people])]
    now = db.ts()
    shifts = db.rows(conn, """SELECT s.id, s.title, s.starts_at, si.name AS site FROM shifts s LEFT JOIN sites si
                              ON si.id = s.site_id WHERE s.ends_at > ? AND (? IS NULL OR s.project_id = ?)
                              ORDER BY s.starts_at LIMIT 30""", (now, project_id, project_id))
    if shifts:
        lines.append("shifts: " + "; ".join(f"shift #{s['id']} {s['title']} ({s['starts_at'][5:16]} UTC)" for s in shifts))
    tasks = db.rows(conn, """SELECT id, title FROM tasks WHERE status NOT IN ('done','cancelled')
                             AND (? IS NULL OR project_id = ?) ORDER BY id DESC LIMIT 30""", (project_id, project_id))
    if tasks:
        lines.append("open tasks: " + "; ".join(f"task #{x['id']} {x['title']}" for x in tasks))
    for label, sql in (("sites", "SELECT name FROM sites WHERE status != 'closed'"),
                       ("warehouses", "SELECT name FROM warehouses"),
                       ("items", "SELECT name FROM items"),
                       ("teams", "SELECT name FROM teams"),
                       ("assets", "SELECT name FROM assets LIMIT 20"),
                       ("planned trainings", "SELECT title AS name FROM trainings WHERE status = 'planned' LIMIT 15")):
        names = [r["name"] for r in db.rows(conn, sql)]
        if names:
            lines.append(f"{label}: " + "; ".join(names))
    lines.append("skills: " + "; ".join(f"{r['code']} ({r['name']})" for r in db.rows(conn, "SELECT code, name FROM skills")))
    inc = db.rows(conn, "SELECT id, name, area FROM projects WHERE status = 'active'")
    lines.append("active incidents: " + ("; ".join(f"{p['name']}" + (f" ({p['area']})" if p["area"] else "")
                                                   for p in inc) or "none"))
    certs = db.rows(conn, """SELECT p.full_name || ' — ' || c.name AS label FROM certificates c JOIN people p
                             ON p.id = c.person_id WHERE c.status = 'pending' LIMIT 10""")
    if certs:
        lines.append("pending certificates: " + "; ".join(c["label"] for c in certs))
    return "\n".join(lines)
