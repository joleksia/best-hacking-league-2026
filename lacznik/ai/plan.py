"""Plan: the understood intent → concrete, checkable steps.

For every action of the intent:
  resolve   names → records (resolve.py); ambiguous or unknown names become questions, never guesses
  decide    empty decidable slots → decision models (decide.py): who, which shift, how much, from where
  link      a record created by an earlier step ("the new volunteer") becomes a reference to that step,
            filled in when the step has run; a skill for a person created in the same plan is folded into
            the create_person step (one approval instead of two)
  reason    the proposal's reason is written by code from the decision, not by the model

Macro actions are expanded here: fill_shifts (Hungarian assignment of every missing place),
staffing_review (the fatigue decision tree in rules.py), supply_review (supplies below 24 h).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .. import db
from ..i18n import t
from ..services import fatigue as fat
from ..services import projects as prj
from . import decide, resolve, rules
from .intents import PLACE_ACTIONS, Action, Slot, catalog
from .tools import ToolContext

LANG_WORDS = {"polski": "pl", "polish": "pl", "polskiego": "pl", "angielski": "en", "english": "en",
              "angielskiego": "en", "ukraiński": "uk", "ukrainian": "uk", "ukraińskiego": "uk", "rosyjski": "ru",
              "russian": "ru", "rosyjskiego": "ru", "niemiecki": "de", "german": "de", "українська": "uk",
              "русский": "ru"}
CREATES = {"create_person": ("person", "full_name", "person_id"), "create_shift": ("shift", "title", "shift_id"),
           "create_skill": ("skill", "name", "code"),
           "open_incident": ("project", "name", "project_id"), "create_task": ("task", "title", "id"),
           "schedule_training": ("training", "title", "id")}


@dataclass
class Step:
    tool: str
    args: dict
    why: str
    action: str
    choices: list[dict] = field(default_factory=list)
    origin: str = "human"      # human: everything was named in the message · ai: a decision model chose something


@dataclass
class Issue:
    kind: str            # ambiguous | not_found | missing | no_choice | gap | dropped
    action: str
    text: str
    detail: dict = field(default_factory=dict)


@dataclass
class Plan:
    steps: list[Step] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    resolutions: list[dict] = field(default_factory=list)
    decisions: list[dict] = field(default_factory=list)


def languages(value: Any) -> list[str]:
    if isinstance(value, list):
        parts = [str(x) for x in value]
    else:
        parts = re.split(r"[,\s/;]+", str(value or ""))
    out = []
    for p in parts:
        k = p.strip().lower()
        k = LANG_WORDS.get(k, k)
        if re.fullmatch(r"[a-z]{2}", k) and k not in out:
            out.append(k)
    return out


def _coerce(value: Any, spec: dict) -> Any:
    typ = spec.get("type")
    if typ in ("integer", "number"):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return int(value) if typ == "integer" else float(value)
        m = re.search(r"-?\d+(?:[.,]\d+)?", str(value))
        if not m:
            raise ValueError(f"not a number: {value!r}")
        num = float(m.group(0).replace(",", "."))
        return int(round(num)) if typ == "integer" else num
    if typ == "boolean":
        return value if isinstance(value, bool) else str(value).strip().lower() in ("true", "1", "yes", "tak", "так", "да")
    if typ == "array":
        return value if isinstance(value, list) else [value]
    if spec.get("enum") and value not in spec["enum"]:
        low = resolve.fold(value)
        for e in spec["enum"]:
            if resolve.fold(e) == low or resolve.fold(e).replace(" ", "_") == low.replace(" ", "_"):
                return e
        raise ValueError(f"{value!r} is not one of {', '.join(spec['enum'])}")
    return value if isinstance(value, (str, int, float, bool)) else str(value)


class Builder:
    def __init__(self, ctx: ToolContext) -> None:
        self.ctx = ctx
        self.conn = ctx.conn
        self.lang = ctx.lang
        self.cat = catalog(ctx.actor)
        self.plan = Plan()
        self.pending: list[resolve.Pending] = []

    # ------------------------------------------------------------ helpers
    def issue(self, kind: str, action: str, text: str, **detail: Any) -> None:
        if any(i.text == text for i in self.plan.issues):
            return                      # the same note once (e.g. the same catalog gap for three people)
        self.plan.issues.append(Issue(kind, action, text, detail))

    def match(self, etype: str, mention: Any, action: str, slot: str, langs: list[str] | None = None) -> Any:
        m = resolve.match(self.conn, etype, mention, project_id=self.ctx.project_id, pending=self.pending,
                          actor=self.ctx.actor, languages=langs)
        self.plan.resolutions.append({"action": action, "slot": slot, **m.brief()})
        what = t("ent_" + etype, self.lang)
        if m.status == "ok":
            return m.value
        if m.status == "ambiguous":
            opts = " / ".join(c["label"] for c in m.candidates[:4])
            self.issue("ambiguous", action, t("o_ambiguous", self.lang, what=what, m=mention, opts=opts),
                       slot=slot, candidates=m.candidates)
        else:
            near = ", ".join(c["label"] for c in m.candidates[:3])
            self.issue("not_found", action, t("o_not_found", self.lang, what=what, m=mention) +
                       (" " + t("o_did_you_mean", self.lang, opts=near) if near else ""), slot=slot)
        raise LookupError(slot)

    def choose(self, fn, *a: Any) -> decide.Choice:
        ch = fn(self.conn, *a)
        self.plan.decisions.append(ch.brief())
        return ch

    def add(self, step: Step) -> None:
        self.plan.steps.append(step)
        if step.tool in CREATES:
            etype, key, fld = CREATES[step.tool]
            label = str(step.args.get(key) or "")
            if step.tool == "schedule_training" and not label:
                label = str(step.args.get("skill_code") or "")
            if label:
                self.pending.append(resolve.Pending(etype, label, len(self.plan.steps) - 1, fld))

    # ------------------------------------------------------------ main
    def build(self, actions: list[dict]) -> Plan:
        for a in actions:
            spec = self.cat.get(a["action"])
            if not spec:
                self.issue("dropped", a["action"], t("o_unknown_action", self.lang, a=a["action"]))
                continue
            try:
                if spec.tool is None:
                    self.macro(spec, a.get("args") or {})
                else:
                    self.action(spec, a.get("args") or {})
            except LookupError:
                continue           # the issue was recorded; this action is not proposed
        self.group_assignments()
        return self.plan

    # ------------------------------------------------------------ incidents are places
    def incident_for(self, action: str, place: str, args: dict, why: list[str]) -> None:
        """Work happens at a place, and every place with work is an incident (project). File the step under the
        incident at that place: a site of an active incident, an active incident by name or area, one opened
        earlier in this plan, or else open a new incident for it in the same plan (a fixed rule, not a guess)."""
        text = place.strip()
        if len(resolve.fold(text)) < 3:
            return
        m = resolve.match(self.conn, "site", text, project_id=self.ctx.project_id)
        if m.status == "ok":
            site = db.row(self.conn, "SELECT id, project_id FROM sites WHERE id = ?", (m.value,))
            args.setdefault("site_id", site["id"])
            if site["project_id"] != self.ctx.project_id:
                args["project_id"] = site["project_id"]
            self.plan.resolutions.append({"action": action, "slot": "place", **m.brief()})
            return
        m = resolve.match(self.conn, "project", text, pending=self.pending)
        self.plan.resolutions.append({"action": action, "slot": "place", **m.brief()})
        if m.status == "ok":
            if m.value != self.ctx.project_id:
                args["project_id"] = m.value
            return
        if m.status == "ambiguous":
            self.issue("ambiguous", action, t("o_ambiguous", self.lang, what=t("ent_project", self.lang), m=text,
                                              opts=" / ".join(c["label"] for c in m.candidates[:4])))
            raise LookupError("place")
        name = t("inc_place_name", "pl", place=text)[:120]
        reason = t("dm_new_incident", self.lang, place=text)
        self.add(Step("open_incident", {"name": name, "location": text, "severity": int(args.get("severity") or 4),
                                        "description": str(args.get("description") or args.get("title") or "")[:600],
                                        "reason": reason}, reason, "open_incident"))
        args["project_id"] = {"$ref": len(self.plan.steps) - 1, "field": "project_id", "label": name}
        why.append(reason)

    # ------------------------------------------------------------ a team on one job is a shift
    def group_assignments(self) -> None:
        """A task has one responsible person; several people sent to the same task are a team on a shift. So
        two or more assign_task steps for one task become: a shift for the team (headcount = number of people,
        the task's skill, project and site), everyone on it, and the first person as the task's lead."""
        groups: dict[str, list[int]] = {}
        for i, st in enumerate(self.plan.steps):
            if st.tool == "assign_task" and st.args.get("task_id") is not None:
                groups.setdefault(json.dumps(st.args["task_id"], sort_keys=True, default=str), []).append(i)
        for idxs in groups.values():
            if len(idxs) < 2:
                continue
            first = self.plan.steps[idxs[0]]
            task = first.args["task_id"]
            if isinstance(task, dict):
                src = self.plan.steps[task["$ref"]].args
                title, skill, project, site = src.get("title"), src.get("required_skill"), src.get("project_id"), src.get("site_id")
            else:
                row = prj.task(self.conn, int(task)) or {}
                title, skill, project, site = row.get("title"), row.get("skill_code"), row.get("project_id"), row.get("site_id")
            people = [self.plan.steps[i].args["person_id"] for i in idxs]
            why = t("dm_team_shift", self.lang, n=len(people), title=title or "?")
            sargs: dict[str, Any] = {"title": t("team_shift_title", "pl", title=title or "?")[:120],
                                     "headcount": len(people), "starts_in_hours": 0, "duration_h": 4, "reason": why}
            for k, v in (("skill_code", skill), ("project_id", project), ("site_id", site)):
                if v:
                    sargs[k] = v
            # in place, so references to other steps keep their numbers
            self.plan.steps[idxs[0]] = Step("create_shift", sargs, why, "assign_task", origin=first.origin)
            sref = {"$ref": idxs[0], "field": "shift_id", "label": sargs["title"]}
            for i in idxs[1:]:
                st = self.plan.steps[i]
                self.plan.steps[i] = Step("assign_shift", {"shift_id": sref, "person_id": st.args["person_id"],
                                                           "reason": why}, why, "assign_task", origin=st.origin)
            self.plan.steps.append(Step("assign_shift", {"shift_id": sref, "person_id": people[0], "reason": why}, why,
                                        "assign_task", origin=first.origin))
            lead = t("dm_task_lead", self.lang)
            self.plan.steps.append(Step("assign_task", {"task_id": task, "person_id": people[0], "reason": lead}, lead,
                                        "assign_task", origin=first.origin))

    def action(self, spec: Action, given: dict) -> None:
        args: dict[str, Any] = {}
        name = spec.name
        langs = languages(given.get("languages")) if "languages" in given else []
        if not langs and given.get("person") and spec.slot("person"):
            # the languages of the person concerned decide e.g. which interpreter skill is meant
            m = resolve.match(self.conn, "person", given["person"], project_id=self.ctx.project_id,
                              pending=self.pending, actor=self.ctx.actor)
            if m.status == "ok" and isinstance(m.value, dict):
                langs = languages(self.plan.steps[m.value["$ref"]].args.get("languages"))
            elif m.status == "ok":
                langs = languages(db.scalar(self.conn, "SELECT languages FROM people WHERE id = ?", (m.value,)))
        for slot in spec.slots:
            if slot.name not in given:
                continue
            v = given[slot.name]
            try:
                args.update(self.slot_value(spec, slot, v, langs))
            except ValueError as e:
                self.issue("missing", name, t("o_bad_value", self.lang, slot=slot.name, why=str(e)))
                raise LookupError(slot.name) from None
        why_parts: list[str] = []
        place = args.pop("_place", None) or (args.get("location") if name == "call_out_volunteers" else None)
        if place and name in PLACE_ACTIONS and not args.get("project_id"):
            self.incident_for(name, str(place), args, why_parts)
        n_decisions = len(self.plan.decisions)
        if name == "relieve_person" and isinstance(args.get("person_id"), int) and \
                not fat.on_duty(self.conn, args["person_id"]):
            # "release Anna" when she is not working right now = take her off her next shift
            try:
                ch = self.choose(decide.shift_of, args["person_id"], self.lang)
            except decide.NoChoice as e:
                self.issue("no_choice", name, str(e))
                raise LookupError(name) from None
            spec = self.cat["unassign_shift"]
            name = spec.name
            args = {"person_id": args["person_id"], "shift_id": ch.value}
            why_parts.append(t("dm_relieve_next", self.lang, shift=ch.label))
        self.decide_missing(spec, args, why_parts)
        # a lookup ("her shift") is not a choice; a pick among people, quantities or warehouses is
        origin = "ai" if any(d.get("model") != "lookup" for d in self.plan.decisions[n_decisions:]) else "human"
        missing = [s.name for s in spec.slots if s.required and args.get(s.param) in (None, "", [])]
        if missing:
            self.issue("missing", name, t("o_missing", self.lang, slots=", ".join(missing), a=name))
            raise LookupError(missing[0])
        codes = args["skill_code"] if name == "grant_skill" and isinstance(args.get("skill_code"), list) else None
        # a skill for a person created earlier in this plan goes into that create_person step
        if name == "grant_skill" and isinstance(args.get("person_id"), dict):
            ref = args["person_id"]["$ref"]
            target = self.plan.steps[ref]
            if target.tool == "create_person":
                have = {x["code"] for x in target.args.get("skills", [])}
                for code in codes or [args["skill_code"]]:
                    if code not in have:
                        target.args.setdefault("skills", []).append({"code": code, "level": int(args.get("level") or 1)})
                target.why += " · " + t("dm_folded", self.lang, skill=", ".join(codes or [args["skill_code"]]))
                return
        if codes:                               # interpreter for several languages: one grant per language
            why = " · ".join(why_parts) or t("dm_as_said", self.lang)
            for code in codes:
                self.add(Step(spec.tool, {**args, "skill_code": code, "reason": why[:500]}, why, name, origin=origin))
            return
        why = " · ".join(why_parts) or t("dm_as_said", self.lang)
        args["reason"] = why[:500]
        self.add(Step(spec.tool, args, why, name, origin=origin))

    def slot_value(self, spec: Action, slot: Slot, v: Any, langs: list[str]) -> dict:
        name = spec.name
        if slot.param == "languages":
            return {slot.param: ",".join(languages(v))}
        if slot.etype is None:
            return {slot.param: _coerce(v, slot.spec)}
        if slot.etype == "skill[]":            # create_person.skills
            out = []
            for item in v if isinstance(v, list) else [v]:
                mention = item.get("skill") or item.get("code") or item.get("name") if isinstance(item, dict) else item
                level = int(item.get("level") or 1) if isinstance(item, dict) and str(item.get("level") or "1").isdigit() else 1
                codes = resolve.interpreter_codes(self.conn, mention, langs)
                if codes is not None:          # one interpreter skill per language the person speaks
                    out += [{"code": c, "level": max(1, min(level, 3))} for c in codes]
                    self.plan.resolutions.append({"action": name, "slot": "skills", "mention": mention, "status": "ok",
                                                  "value": codes, "label": ", ".join(codes), "score": 1.0})
                    self.interpreter_note(name, langs, codes)
                    continue
                m = resolve.match(self.conn, "skill", mention, languages=langs)
                self.plan.resolutions.append({"action": name, "slot": "skills", **m.brief()})
                if m.status == "ok":
                    out.append({"code": m.value, "level": max(1, min(level, 3))})
                else:
                    self.issue("gap", name, t("o_skill_gap", self.lang, m=mention))
            return {slot.param: out}
        if slot.etype == "team":
            return {slot.param: self.match_label("team", v, name, slot.name)}
        if slot.etype.endswith("[]"):        # may include people created earlier in this plan (references)
            return {slot.param: [self.match(slot.etype[:-2], item, name, slot.name)
                                 for item in (v if isinstance(v, list) else [v])]}
        if slot.etype == "project" and name in PLACE_ACTIONS:
            m = resolve.match(self.conn, "project", v, pending=self.pending)
            self.plan.resolutions.append({"action": name, "slot": slot.name, **m.brief()})
            if m.status == "ok":
                return {slot.param: m.value}
            return {"_place": v}          # not an active incident: treat it as the place (filed by incident_for)
        if slot.etype == "skill" and name == "schedule_training":
            # a training a supervisor asks for does not need a catalog skill: create it without one and say so
            m = resolve.match(self.conn, "skill", v, pending=self.pending, languages=langs)
            self.plan.resolutions.append({"action": name, "slot": slot.name, **m.brief()})
            if m.status == "ok":
                return {slot.param: m.value}
            self.issue("gap", name, t("o_training_no_skill", self.lang, m=v))
            return {}
        if slot.etype == "skill":
            codes = resolve.interpreter_codes(self.conn, v, langs)
            if codes:
                self.interpreter_note(name, langs, codes)
                return {slot.param: codes if name == "grant_skill" else codes[0]}
            return {slot.param: self.match("skill", v, name, slot.name, langs)}
        return {slot.param: self.match(slot.etype, v, name, slot.name)}

    def match_label(self, etype: str, v: Any, action: str, slot: str) -> str:
        m = resolve.match(self.conn, etype, v)
        self.plan.resolutions.append({"action": action, "slot": slot, **m.brief()})
        if m.status != "ok":
            self.match(etype, v, action, slot)      # records the question and stops this action
        return m.label

    def interpreter_note(self, action: str, langs: list[str], codes: list[str]) -> None:
        gap = resolve.interpreter_gap(self.conn, langs)
        if gap:
            self.issue("gap", action, t("o_interpreter_gap", self.lang, langs=", ".join(gap), code=", ".join(codes) or "—"))

    # ------------------------------------------------------------ decision models for empty slots
    def decide_missing(self, spec: Action, args: dict, why: list[str]) -> None:
        name, lang = spec.name, self.lang
        try:
            if name in ("swap_shift", "unassign_shift") and not args.get("shift_id"):
                who = args.get("from_person_id") or args.get("person_id")
                if who and not isinstance(who, dict):
                    ch = self.choose(decide.shift_of, int(who), lang)
                    args["shift_id"] = ch.value
                    why.append(ch.why)
            if name == "swap_shift" and args.get("shift_id") and not args.get("to_person_id") \
                    and not isinstance(args["shift_id"], dict):
                ch = self.choose(decide.best_for_shift, int(args["shift_id"]), lang,
                                 {int(args["from_person_id"])} if args.get("from_person_id") else set())
                args["to_person_id"] = ch.value
                why.append(ch.why)
            if name == "assign_shift" and args.get("shift_id") and not args.get("person_id") \
                    and not isinstance(args["shift_id"], dict):
                ch = self.choose(decide.best_for_shift, int(args["shift_id"]), lang)
                args["person_id"] = ch.value
                why.append(ch.why)
            if name == "assign_task" and args.get("task_id") and not args.get("person_id") \
                    and not isinstance(args["task_id"], dict):
                ch = self.choose(decide.best_for_task, int(args["task_id"]), lang)
                args["person_id"] = ch.value
                why.append(ch.why)
            # relieve_person: the replacement is not chosen here; it is asked as a follow-up (followup.py)
            if name == "reserve_stock" and args.get("item_id") and args.get("site_id"):
                if not args.get("qty"):
                    ch = self.choose(decide.supply_need, int(args["item_id"]), int(args["site_id"]), lang)
                    args["qty"] = ch.value
                    why.append(ch.why)
                if not args.get("warehouse_id"):
                    ch = self.choose(decide.best_warehouse, int(args["item_id"]), float(args["qty"]), lang)
                    args["warehouse_id"] = ch.value
                    why.append(ch.why)
                if not args.get("priority"):
                    args["priority"] = decide.supply_priority(self.conn, int(args["item_id"]), int(args["site_id"]))
        except decide.NoChoice as e:
            self.issue("no_choice", name, str(e))
            raise LookupError(name) from None

    # ------------------------------------------------------------ macro actions
    def macro(self, spec: Action, given: dict) -> None:
        lang = self.lang
        if spec.name == "fill_shifts":
            if given.get("shift"):
                ids = [self.match("shift", given["shift"], spec.name, "shift")]
            else:
                ids = decide.short_shifts(self.conn, self.ctx.project_id)
            if not ids:
                self.issue("no_choice", spec.name, t("dm_no_short", lang))
                return
            assigned, short = decide.fill_shifts(self.conn, [int(i) for i in ids], lang)
            self.plan.decisions.append({"model": "hungarian", "assignments": assigned, "shortfalls": short})
            for a in assigned:
                self.add(Step("assign_shift", {"shift_id": a["shift_id"], "person_id": a["person_id"],
                                               "reason": a["why"][:500]}, a["why"], spec.name, origin="ai"))
            for s in short:
                self.issue("no_choice", spec.name, t("dm_short", lang, title=s["title"], n=s["missing"]) + " " + s["why"])
            return
        tools = {"staffing_review": ("swap_shift", "relieve_person", "assign_shift", "notify_people"),
                 "supply_review": ("reserve_stock",)}[spec.name]
        suggestions = [s for s in rules.plan(self.conn, self.ctx.project_id) if s["tool"] in tools]
        if spec.name == "staffing_review":
            suggestions = [s for s in suggestions if s["tool"] != "notify_people" or "olontariusz" in
                           str(s["args"].get("title", ""))]
        self.plan.decisions.append({"model": "decision_tree" if spec.name == "staffing_review" else "forecast",
                                    "suggestions": len(suggestions)})
        if not suggestions:
            self.issue("no_choice", spec.name, t("dm_nothing_to_fix", lang))
        for s in suggestions:
            self.add(Step(s["tool"], dict(s["args"]), s["args"].get("reason") or s["rationale"], spec.name, origin="ai"))


def build(ctx: ToolContext, actions: list[dict]) -> Plan:
    return Builder(ctx).build(actions)
