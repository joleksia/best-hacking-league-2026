"""Assistant pipeline with a scripted fake model: understand → resolve → decide → plan → guard → verifier →
policy, plus rules, reporter and the LLM client."""
from __future__ import annotations

import httpx
import pytest

from lacznik import db, logbook
from lacznik.ai import autopilot, decide, llm, pipeline, proposals, reporter, resolve, rules
from lacznik.ai.tools import ToolContext
from lacznik.services import fatigue as fat
from lacznik.services.people import SYSTEM_ACTOR

from .conftest import FakeLLM, act, pid, shift_id, staff

MED_NIGHT = "Punkt medyczny — noc"


@pytest.fixture()
def online(monkeypatch):
    monkeypatch.setattr(llm, "available", lambda role: True)


def _on_shift(conn, sid):
    return {a["person_id"] for a in fat.shift(conn, sid)["assigned"]}


# ---------------------------------------------------------------- names, decisions, checks
def test_swap_by_name_is_resolved_verified_and_executed(conn, online, monkeypatch):
    intent = act(("swap_shift", {"from_person": "Annę Kowalską", "to_person": "Ołeh Kowalenko", "shift": MED_NIGHT}))
    monkeypatch.setattr(llm, "chat", FakeLLM(intent))
    events = []
    res = pipeline.run(conn, "Zamień Annę na Ołeha na nocnym dyżurze", staff(conn), on_event=events.append)
    p = res["proposals"][0]
    assert res["mode"] == "ai" and p["tool"] == "swap_shift" and p["status"] == "executed", res
    assert {v["verifier"] for v in p["verdicts"]} == {"verifier_1"}
    assert pid(conn, "Ołeh Kowalenko") in _on_shift(conn, shift_id(conn, MED_NIGHT))
    assert "✅" in res["answer"]
    assert [e["type"] for e in events][:1] == ["understand"] and any(e["type"] == "verify" for e in events)
    assert logbook.verify_chain(conn)["ok"]


def test_replacement_is_chosen_by_the_decision_model_not_the_language_model(conn, online, monkeypatch):
    monkeypatch.setattr(llm, "chat", FakeLLM(act(("swap_shift", {"from_person": "Anna Kowalska"}))))
    sid = shift_id(conn, MED_NIGHT)
    best = next(c for c in fat.candidates_for_shift(conn, sid, limit=50)
                if c["eligible"] and c["person_id"] != pid(conn, "Anna Kowalska"))
    res = pipeline.run(conn, "Znajdź zastępstwo za Annę", staff(conn))
    p = res["proposals"][0]
    args = proposals.get(conn, p["id"])["args_obj"]
    assert args["shift_id"] == sid and args["to_person_id"] == best["person_id"]        # her shift, the top candidate
    assert p["status"] == "executed" and "/100" in p["why"] and best["name"] in res["answer"]


def test_unsure_verifier_waits_for_human_then_human_approves(conn, online, monkeypatch):
    # the replacement is the AI's choice here, so a doubtful verifier means a human decides
    monkeypatch.setattr(llm, "chat", FakeLLM(act(("swap_shift", {"from_person": "Anna Kowalska"})),
                                             verdicts={"verifier_1": "uncertain"}))
    p = pipeline.run(conn, "Znajdź zastępstwo za Annę", staff(conn))["proposals"][0]
    assert p["status"] == "pending" and p["origin"] == "ai"
    assert proposals.approve(conn, p["id"], staff(conn))["status"] == "executed"


def test_verifier_rejection_means_rejected(conn, online, monkeypatch):
    monkeypatch.setattr(llm, "chat", FakeLLM(act(("swap_shift", {"from_person": "Anna Kowalska"})),
                                             verdicts={"verifier_1": "reject"}))
    assert pipeline.run(conn, "Znajdź zastępstwo za Annę", staff(conn))["proposals"][0]["status"] == "rejected"
    # a supervisor's own command the verifier thinks was misread: nothing changes until they confirm
    intent = act(("swap_shift", {"from_person": "Anna Kowalska", "to_person": "Ołeh Kowalenko", "shift": MED_NIGHT}))
    monkeypatch.setattr(llm, "chat", FakeLLM(intent, verdicts={"verifier_1": "reject"}))
    p = pipeline.run(conn, "Zamień Annę na Ołeha", staff(conn))["proposals"][0]
    assert p["status"] == "pending" and p["origin"] == "human"


def test_guard_blocks_unqualified_replacement_even_if_models_approve(conn, online, monkeypatch):
    intent = act(("swap_shift", {"from_person": "Anna Kowalska", "to_person": "Julia Adamczyk", "shift": MED_NIGHT}))
    monkeypatch.setattr(llm, "chat", FakeLLM(intent))
    p = pipeline.run(conn, "Zamień Annę na Julię", staff(conn))["proposals"][0]
    assert p["status"] == "blocked" and p["guard"]
    assert pid(conn, "Anna Kowalska") in _on_shift(conn, shift_id(conn, MED_NIGHT))


def test_high_risk_waits_unless_a_supervisor_commanded_it(conn, online, monkeypatch):
    shelter = db.scalar(conn, "SELECT id FROM shelters WHERE id NOT IN (SELECT shelter_id FROM sites "
                              "WHERE shelter_id IS NOT NULL) LIMIT 1")
    ctx = ToolContext(conn=conn, actor=SYSTEM_ACTOR, project_id=db.scalar(conn, "SELECT id FROM projects LIMIT 1"),
                      run_id="r-high", source="rules", request_text="overflow")
    p = proposals.create(ctx, "activate_shelter", {"shelter_id": shelter, "capacity": 60, "reason": "overflow"}, "x", "rules")
    assert proposals.settle(ctx, [p])[0]["status"] == "pending"                # the AI may not open a site alone
    monkeypatch.setattr(llm, "chat", FakeLLM(act(("activate_shelter", {"shelter": shelter, "capacity": 60}))))
    done = pipeline.run(conn, "Otwórz ten punkt jako miejsce na 60 osób", staff(conn))["proposals"][0]
    assert done["status"] == "executed" and done["origin"] == "human"         # the supervisor decided


def test_ambiguous_name_is_a_question_not_a_guess(conn, online, monkeypatch):
    from lacznik.services import people as ppl
    ppl.create_person(conn, {"full_name": "Anna Nowak", "role": "volunteer"}, staff(conn))
    task = db.row(conn, "SELECT id, title FROM tasks WHERE status = 'open' ORDER BY id LIMIT 1")
    monkeypatch.setattr(llm, "chat", FakeLLM(act(("assign_task", {"task": f"task #{task['id']}", "person": "Anna"}))))
    res = pipeline.run(conn, "Daj to zadanie Annie", staff(conn))
    assert res["proposals"] == [] and "Anna Kowalska" in res["answer"] and "Anna Nowak" in res["answer"]
    assert "❓" in res["answer"]


def test_a_made_up_id_is_never_used(conn, online, monkeypatch):
    monkeypatch.setattr(llm, "chat", FakeLLM(act(("assign_shift", {"shift": "#99999", "person": "Kacper Mazur"}))))
    res = pipeline.run(conn, "Kacper na dyżur 99999", staff(conn))
    assert res["proposals"] == [] and "❓" in res["answer"]
    # a real id whose label does not match the words is not trusted either
    sid = shift_id(conn, MED_NIGHT)
    m = resolve.match(conn, "shift", f"shift #{sid} Wydawanie paczek żywnościowych na stadionie")
    assert m.status != "ok" or m.value != sid


def test_names_survive_inflection_cyrillic_and_aliases(conn):
    assert resolve.match(conn, "person", "Iryny").label == "Iryna Bondarenko"
    assert resolve.match(conn, "person", "Олег Коваленко").label == "Ołeh Kowalenko"
    assert resolve.match(conn, "person", "Marek").status == "none"                  # not "Maria"
    assert resolve.match(conn, "skill", "first aid").value == "first_aid"
    assert resolve.match(conn, "skill", "перекладач").value == "interpreter_uk"
    assert resolve.match(conn, "item", "water").label == "Woda pitna"
    assert resolve.match(conn, "location", "Magazyn Główny").value.startswith("warehouse:")


# ---------------------------------------------------------------- the reported bug: interpreter for a new person
def test_new_person_and_their_skill_in_one_message(conn, online, monkeypatch):
    intent = act(("create_person", {"full_name": "Olena Szewczenko", "languages": ["en", "pl", "ru", "uk"]}),
                 ("grant_skill", {"person": "Olena Szewczenko", "skill": "interpreter"}))
    monkeypatch.setattr(llm, "chat", FakeLLM(intent))
    res = pipeline.run(conn, "Dodaj Olenę Szewczenko, tłumaczka en/pl/ru/uk", staff(conn))
    assert [p["tool"] for p in res["proposals"]] == ["create_person"]          # the skill is folded into onboarding
    assert res["proposals"][0]["status"] == "executed", res
    person = db.row(conn, "SELECT * FROM people WHERE full_name = 'Olena Szewczenko'")
    from lacznik.services import people as ppl
    assert ppl.skill_level(conn, person["id"], db.scalar(conn, "SELECT id FROM skills WHERE code = 'interpreter_uk'")) == 1
    assert person["languages"] == "en,pl,ru,uk"
    codes = {s["code"] for s in ppl.person_skills(conn, person["id"])}
    assert {"interpreter_en", "interpreter_ru", "interpreter_uk"} <= codes    # one skill per language pair


def test_plan_steps_depend_on_each_other(conn, monkeypatch):
    who = db.scalar(conn, "SELECT full_name FROM people WHERE id = ?", (_idle_volunteer(conn),))
    intent = act(("create_shift", {"title": "Nocne patrole", "starts_in_hours": 30, "duration_h": 4, "headcount": 1}),
                 ("assign_shift", {"shift": "Nocne patrole", "person": who}))
    monkeypatch.setattr(llm, "available", lambda role: role == "planner")
    monkeypatch.setattr(llm, "chat", FakeLLM(intent))
    db.set_setting(conn, "autonomy", "manual")
    res = pipeline.run(conn, f"Utwórz dyżur Nocne patrole i daj na niego {who}", staff(conn))
    # the supervisor's own command: both steps run, the second with the id the first one created
    assert [p["status"] for p in res["proposals"]] == ["executed", "executed"], res["answer"]
    new_shift = db.scalar(conn, "SELECT id FROM shifts WHERE title = 'Nocne patrole'")
    assert pid(conn, who) in _on_shift(conn, new_shift)
    # steps the AI proposed wait in manual mode, and a step never runs before the one it depends on
    from lacznik.services import projects as prj
    ctx = ToolContext(conn=conn, actor=staff(conn), project_id=prj.default_project_id(conn),
                      run_id="r-dep", source="chat", request_text="x")
    first = proposals.create(ctx, "create_shift", {"title": "Dyżur B", "starts_in_hours": 40, "duration_h": 4,
                                                   "headcount": 1, "reason": "x"}, "x", "assistant")
    second = proposals.create(ctx, "assign_shift", {"shift_id": {"$ref": first["id"], "field": "shift_id"},
                                                    "person_id": pid(conn, who), "reason": "x"}, "x", "assistant")
    out = proposals.settle(ctx, [first, second])
    assert [p["status"] for p in out] == ["pending", "pending"], [p["guard_list"] for p in out]
    with pytest.raises(Exception):
        proposals.approve(conn, second["id"], staff(conn))
    done = proposals.approve_many(conn, [first["id"], second["id"]], staff(conn))
    assert [d["status"] for d in done] == ["executed", "executed"], done


# ---------------------------------------------------------------- questions, small talk, parser
def test_question_is_answered_from_facts_collected_by_code(conn, online, monkeypatch):
    fake = FakeLLM({"language": "pl", "kind": "ask", "ask": {"topics": ["fatigue"], "about": {"person": "Anna Kowalska"}}},
                   answer="Anna ma zmęczenie 40%.")
    monkeypatch.setattr(llm, "chat", fake)
    res = pipeline.run(conn, "Jak zmęczona jest Anna?", staff(conn))
    assert res["answer"] == "Anna ma zmęczenie 40%." and res["proposals"] == []
    assert "fatigue_board" in fake.facts[0] and "person_profile" in fake.facts[0]
    assert "Anna Kowalska" in fake.prompts[0]                       # the model saw real names to copy, not ids


def test_small_talk_gets_a_reply_and_no_actions(conn, online, monkeypatch):
    monkeypatch.setattr(llm, "chat", FakeLLM({"language": "en", "kind": "chat", "reply": "Hi! How can I help?"}))
    res = pipeline.run(conn, "Hello baby", staff(conn))
    assert res["answer"] == "Hi! How can I help?" and res["proposals"] == []


def test_models_down_midway_falls_back_to_rules(conn, online, monkeypatch):
    def broken(*a, **k):
        raise llm.AllModelsDown("network")
    monkeypatch.setattr(llm, "chat", broken)
    res = pipeline.run(conn, "Status?", staff(conn))
    assert res["mode"] == "rules" and "Tryb reguł" in res["answer"]


def test_parser_reads_commands_without_a_model(conn):
    assert not llm.available("planner")                           # no keys in tests
    res = pipeline.run(conn, "Zamień Annę Kowalską na Ołeha Kowalenko", staff(conn))
    p = res["proposals"][0]
    # a clear command with exact names runs even without a model; the supervisor gave every name
    assert res["mode"] == "rules" and p["tool"] == "swap_shift" and p["status"] == "executed", res["answer"]
    args = proposals.get(conn, p["id"])["args_obj"]
    assert args["from_person_id"] == pid(conn, "Anna Kowalska") and args["to_person_id"] == pid(conn, "Ołeh Kowalenko")
    from lacznik.ai import trace
    rules_used = {s["data"]["rule"] for s in trace.get_run(conn, res["run_id"])["steps"] if s["kind"] == "decision"}
    assert rules_used == {"dr_human_command"}
    # free text the parser can only guess at (a new incident) waits for a human
    fire = pipeline.run(conn, "we need min 10 volunteers to help with a fire near Warsaw, buildings have collapsed",
                        staff(conn))
    inc = fire["proposals"][0]
    assert inc["tool"] == "open_incident" and inc["status"] == "pending"
    assert proposals.get(conn, inc["id"])["args_obj"]["volunteers_needed"] == 10


# ---------------------------------------------------------------- decision models
def test_hungarian_beats_greedy():
    # greedy gives row 0 its cheapest column (1) and leaves row 1 with nothing it can do
    assert decide.hungarian([[10, 1, 10 ** 6], [10 ** 6, 5, 10 ** 6]]) == [0, 1]
    assert decide.hungarian([[4, 1, 3], [2, 0, 5], [3, 2, 2]]) == [1, 0, 2]


def test_fill_shifts_never_books_one_person_twice(conn, online, monkeypatch):
    a = _shift(conn, "Wydawanie posiłków", 1, 4, headcount=2)
    b = _shift(conn, "Sprzątanie sali", 1, 4, headcount=2)
    monkeypatch.setattr(llm, "chat", FakeLLM(act(("fill_shifts", {}))))
    res = pipeline.run(conn, "Uzupełnij dyżury", staff(conn))
    fills = [proposals.get(conn, p["id"])["args_obj"] for p in res["proposals"] if p["tool"] == "assign_shift"]
    mine = [f for f in fills if f["shift_id"] in (a, b)]
    assert len(mine) == 4 and len({f["person_id"] for f in mine}) == 4
    assert all(p["status"] == "executed" for p in res["proposals"] if p["tool"] == "assign_shift")


def test_trace_records_every_stage_and_is_signed_in_the_black_box(conn, online, monkeypatch):
    from lacznik.ai import trace
    monkeypatch.setattr(llm, "chat", FakeLLM(act(("swap_shift", {"from_person": "Anna Kowalska"}))))
    res = pipeline.run(conn, "Znajdź zastępstwo za Annę", staff(conn))
    run = trace.get_run(conn, res["run_id"])
    kinds = [s["kind"] for s in run["steps"]]
    for k in ("understand", "resolve", "decide", "plan", "proposal", "verify", "decision", "answer"):
        assert k in kinds, (k, kinds)
    prop = next(s for s in run["steps"] if s["kind"] == "proposal")
    assert prop["tool"] == "swap_shift" and "/100" in prop["data"]["reason"]
    assert next(s for s in run["steps"] if s["kind"] == "decision")["data"]["rule"] == "dr_verified"
    assert run["integrity"]["state"] == "ok" and run["integrity"]["anchored"]
    entry = db.row(conn, "SELECT text, data FROM log WHERE id = ?", (run["log_id"],))
    assert res["run_id"] in entry["text"] and run["digest"] in entry["data"]
    conn.execute("UPDATE ai_steps SET content = '{\"reason\": \"edited\"}' WHERE run_id = ? AND kind = 'proposal'",
                 (res["run_id"],))
    conn.commit()
    assert trace.get_run(conn, res["run_id"])["integrity"]["state"] == "bad"


# ---------------------------------------------------------------- incidents, plans, policy
FIRE = ("We have a situation in Warsaw The Tide where there is a building fire affecting approximately 89 people. "
        "We are missing potentially 8 people. We need min 5 volunteers to help find people in the ruins. Also, we "
        "need supplies, 30 litres drinking water, 50 sandwiches, medical packs (5-10), 20 AA batteries.")


def _incident(name="Pożar — The Tide (Warszawa)", location="The Tide, Warszawa"):
    return act(("open_incident", {"name": name, "location": location, "severity": 5, "people_affected": 89,
                                  "missing_unconfirmed": 8, "description": "Pożar budynku ugaszony, straż na miejscu.",
                                  "volunteers_needed": 5, "duration_h": 4,
                                  "supplies": ["woda pitna: 30 l", "kanapki: 50", "apteczki: 5-10", "baterie AA: 20"]}),
               lang="en")


def _three_steps():
    return act(("create_task", {"title": "Pożar The Tide — poszukiwanie 8 zaginionych", "severity": 5,
                                "people_affected": 89, "description": "~8 zaginionych (niepotwierdzone)"}),
               ("create_task", {"title": "Dostawa dla The Tide", "severity": 4,
                                "description": "woda 30 l; 50 kanapek; 5-10 apteczek; 20 baterii AA"}),
               ("call_out_volunteers", {"title": "Poszukiwania w gruzach", "count": 5, "location": "The Tide",
                                        "starts_in_hours": 0, "duration_h": 4}))


def _ai_steps(conn):
    """Three steps in which the AI chooses something (who / how much / from where), so the policy applies."""
    from lacznik.services import projects as prj
    task = next(x for x in prj.tasks(conn, None, open_only=True)
                if x["status"] == "open" and any(c["eligible"] for c in prj.candidates_for_task(conn, x["id"], limit=50)))
    site = db.scalar(conn, "SELECT name FROM sites WHERE name LIKE 'Schronienie A%'")
    return act(("assign_task", {"task": f"task #{task['id']}"}),
               ("swap_shift", {"from_person": "Anna Kowalska"}),
               ("reserve_stock", {"item": "Woda pitna", "site": site}))


def test_ai_opens_each_incident_as_its_own_project(conn, online, monkeypatch):
    mokotow = db.scalar(conn, "SELECT id FROM projects WHERE status = 'active' ORDER BY id LIMIT 1")
    tasks_before = db.scalar(conn, "SELECT COUNT(*) FROM tasks WHERE project_id = ?", (mokotow,))
    monkeypatch.setattr(llm, "chat", FakeLLM(_incident()))
    res = pipeline.run(conn, FIRE, staff(conn), session_id="web-test")
    p = next(x for x in res["proposals"] if x["tool"] == "open_incident")
    assert p["status"] == "executed", p
    new = db.row(conn, "SELECT * FROM projects WHERE name = 'Pożar — The Tide (Warszawa)'")
    assert new and new["id"] != mokotow and new["status"] == "active" and new["area"] == "The Tide, Warszawa"
    from lacznik.services import projects as prj
    assert [s["full_name"] for s in prj.supervisors(conn, new["id"])] == ["Ewa Zielińska"]   # the requester
    titles = [x["title"] for x in prj.tasks(conn, new["id"])]
    assert len(titles) == 2 and any("Dostawa" in x for x in titles)
    supplies = next(x for x in prj.tasks(conn, new["id"]) if "Dostawa" in x["title"])
    assert "baterie AA: 20" in supplies["description"]
    shift = db.row(conn, "SELECT * FROM shifts WHERE project_id = ?", (new["id"],))
    assert shift["headcount"] == 5
    assert db.scalar(conn, "SELECT COUNT(*) FROM tasks WHERE project_id = ?", (mokotow,)) == tasks_before
    assert db.get_setting(conn, "session_project:web-test") == str(new["id"])
    monkeypatch.setattr(llm, "chat", FakeLLM(_incident()))
    again = pipeline.run(conn, FIRE, staff(conn), session_id="web-test")
    dup = next(x for x in again["proposals"] if x["tool"] == "open_incident")
    assert dup["status"] == "blocked" and "already open" in dup["guard"][0]
    assert db.scalar(conn, "SELECT project_id FROM ai_runs WHERE run_id = ?", (again["run_id"],)) == new["id"]
    monkeypatch.setattr(llm, "chat", FakeLLM(_incident("Zawalenie — ul. Prosta 1", "ul. Prosta 1, Warszawa")))
    third = pipeline.run(conn, "Zawalenie budynku przy ul. Prostej 1", staff(conn))
    assert next(x for x in third["proposals"] if x["tool"] == "open_incident")["status"] == "executed"
    assert logbook.verify_chain(conn)["ok"]


def test_calling_out_volunteers_picks_only_rested_people(conn, online, monkeypatch):
    monkeypatch.setattr(llm, "chat", FakeLLM(act(("call_out_volunteers", {
        "title": "Wsparcie przy gruzowisku", "count": 10, "location": "okolice The Tide", "duration_h": 4}))))
    res = pipeline.run(conn, "we need min 10 volunteers at the rubble", staff(conn))
    assert res["proposals"][0]["status"] == "executed", res["proposals"]
    sh = db.row(conn, "SELECT * FROM shifts WHERE title LIKE 'Wsparcie przy gruzowisku%'")
    assert sh["headcount"] == 10
    for row in db.rows(conn, "SELECT person_id FROM shift_assignments WHERE shift_id = ?", (sh["id"],)):
        assert fat.fatigue(conn, row["person_id"])["level"] != "red"


def test_verifier_unreachable_means_guard_only_not_stalling(conn, monkeypatch):
    monkeypatch.setattr(llm, "available", lambda role: role == "planner")
    monkeypatch.setattr(llm, "chat", FakeLLM(_ai_steps(conn)))
    res = pipeline.run(conn, "Przydziel zadanie, znajdź zastępstwo za Annę, zarezerwuj wodę", staff(conn))
    assert {p["status"] for p in res["proposals"]} == {"executed"}, res["answer"]
    from lacznik.ai import trace
    assert {s["data"]["rule"] for s in trace.get_run(conn, res["run_id"])["steps"] if s["kind"] == "decision"} \
        == {"dr_guard_only"}


def test_manual_mode_gives_one_plan_and_one_decision(conn, monkeypatch):
    db.set_setting(conn, "autonomy", "manual")
    monkeypatch.setattr(llm, "available", lambda role: role == "planner")
    monkeypatch.setattr(llm, "chat", FakeLLM(_ai_steps(conn)))
    res = pipeline.run(conn, "Przydziel zadanie, znajdź zastępstwo za Annę, zarezerwuj wodę", staff(conn))
    assert {p["status"] for p in res["proposals"]} == {"pending"}, res["answer"]
    v = res["proposals"][0]["verdicts"][0]
    assert v["verdict"] == "unavailable" and "OPENROUTER_API_KEY not set" in v["reason"]
    plans = proposals.pending_plans(conn)
    assert len(plans) == 1 and len(plans[0]["items"]) == 3 and plans[0]["run_id"] == res["run_id"]
    ids = sorted(p["id"] for p in plans[0]["items"])
    done = proposals.approve_many(conn, ids[:2], staff(conn))
    assert [d["status"] for d in done] == ["executed", "executed"]
    proposals.reject_plan(conn, res["run_id"], staff(conn), "not needed")
    assert proposals.pending_plans(conn) == []
    # the supervisor's own commands do not wait, even in manual mode
    monkeypatch.setattr(llm, "chat", FakeLLM(_three_steps()))
    own = pipeline.run(conn, "Pożar w The Tide, brakuje 8 osób, potrzebujemy 5 wolontariuszy i zapasów", staff(conn))
    assert {p["status"] for p in own["proposals"]} == {"executed"}
    assert logbook.verify_chain(conn)["ok"]


def test_old_pending_proposals_without_trace_are_still_grouped(conn, monkeypatch):
    db.set_setting(conn, "autonomy", "manual")
    monkeypatch.setattr(llm, "available", lambda role: role == "planner")
    monkeypatch.setattr(llm, "chat", FakeLLM(_ai_steps(conn)))
    res = pipeline.run(conn, "Przydziel zadanie, znajdź zastępstwo za Annę, zarezerwuj wodę", staff(conn))
    conn.execute("DELETE FROM ai_steps WHERE run_id = ?", (res["run_id"],))
    conn.execute("DELETE FROM ai_runs WHERE run_id = ?", (res["run_id"],))
    conn.commit()
    plans = proposals.pending_plans(conn)
    assert len(plans) == 1 and plans[0]["run_id"] == res["run_id"] and not plans[0]["has_trace"]
    assert len(plans[0]["items"]) == 3


# ---------------------------------------------------------------- supervisor actions in chat
def test_supervisor_onboards_a_new_volunteer_through_chat(conn, online, monkeypatch):
    intent = act(("create_person", {"full_name": "Katarzyna Nowak", "team": "Schron A", "languages": "pl,en",
                                    "driving_license": "B", "phone": "600100200", "emergency_name": "Jan Nowak",
                                    "emergency_phone": "600300400",
                                    "skills": [{"skill": "pierwsza pomoc", "level": 2}, {"skill": "gotowanie"}]}))
    monkeypatch.setattr(llm, "chat", FakeLLM(intent))
    res = pipeline.run(conn, "Dodaj nową wolontariuszkę Katarzynę Nowak, zespół Schron A, pierwsza pomoc poz. 2, "
                             "gotowanie, tel. 600100200", staff(conn))
    p = res["proposals"][0]
    assert p["tool"] == "create_person" and p["status"] == "executed", res
    person = db.row(conn, "SELECT * FROM people WHERE full_name = 'Katarzyna Nowak'")
    assert person["role"] == "volunteer" and person["phone"] == "600100200" and person["emergency_phone"] == "600300400"
    assert person["team_id"] == db.scalar(conn, "SELECT id FROM teams WHERE name = 'Zespół Schron A'")
    from lacznik.services import people as ppl_
    assert ppl_.skill_level(conn, person["id"], db.scalar(conn, "SELECT id FROM skills WHERE code = 'first_aid'")) == 2
    assert ppl_.skill_level(conn, person["id"], db.scalar(conn, "SELECT id FROM skills WHERE code = 'cooking'")) == 1
    entry = db.row(conn, "SELECT actor_label FROM log WHERE text LIKE '%Katarzyna Nowak%' ORDER BY id LIMIT 1")
    assert "Ewa Zielińska" in entry["actor_label"] and "asystenta AI" in entry["actor_label"]
    assert "600100200" not in str(proposals.get(conn, p["id"])["result"])
    assert "600100200" not in res["answer"]
    assert logbook.verify_chain(conn)["ok"]


def test_supervisor_records_facts_through_chat_in_one_message(conn, online, monkeypatch):
    water = db.scalar(conn, "SELECT id FROM items WHERE category = 'water' ORDER BY id LIMIT 1")
    wh = db.row(conn, "SELECT id, name FROM warehouses ORDER BY id LIMIT 1")
    task = db.row(conn, "SELECT id, title FROM tasks WHERE status = 'open' ORDER BY id LIMIT 1")
    on_duty = db.row(conn, """SELECT p.id, p.full_name FROM work_sessions w JOIN people p ON p.id = w.person_id
                              WHERE w.ends_at IS NULL ORDER BY w.id LIMIT 1""")
    cert = db.row(conn, """SELECT c.id, p.full_name || ' — ' || c.name AS label FROM certificates c JOIN people p
                           ON p.id = c.person_id WHERE c.status = 'pending' ORDER BY c.id LIMIT 1""")
    inv_ = __import__("lacznik.services.inventory", fromlist=["x"])
    before = inv_.on_hand(conn, water, "warehouse", wh["id"])
    intent = act(("receive_stock", {"item": "woda", "qty": "120 l", "location": wh["name"]}),
                 ("update_task_status", {"task": f"task #{task['id']} {task['title']}", "status": "in_progress"}),
                 ("record_attendance", {"person": on_duty["full_name"], "action": "check_out"}),
                 ("verify_certificate", {"certificate": cert["label"], "approve": True}),
                 ("add_log_note", {"text": "Radio: OSP Sadyba na miejscu", "channel": "radio"}))
    monkeypatch.setattr(llm, "chat", FakeLLM(intent))
    res = pipeline.run(conn, "Przyjechało 120 l wody, ekipa ruszyła do zadania, poszedł do domu, certyfikat "
                             "sprawdzony, radio: OSP Sadyba na miejscu", staff(conn))
    status = {p["tool"]: p["status"] for p in res["proposals"] if p["origin"] != "suggestion"}
    assert set(status.values()) == {"executed"} and len(status) == 5, (status, res["answer"])
    # the person who went home left a place on a running shift: who takes it is asked, not done
    assert all(p["status"] == "pending" for p in res["proposals"] if p["origin"] == "suggestion")
    assert inv_.on_hand(conn, water, "warehouse", wh["id"]) == before + 120
    assert db.scalar(conn, "SELECT status FROM tasks WHERE id = ?", (task["id"],)) == "in_progress"
    assert db.scalar(conn, "SELECT COUNT(*) FROM work_sessions WHERE person_id = ? AND ends_at IS NULL", (on_duty["id"],)) == 0
    assert db.scalar(conn, "SELECT status FROM certificates WHERE id = ?", (cert["id"],)) == "verified"
    assert logbook.verify_chain(conn)["ok"]


def test_action_catalog_has_no_id_slots(conn):
    from lacznik.ai.intents import catalog
    for a in catalog(staff(conn)).values():
        for s in a.slots:
            assert not s.name.endswith("_id") and not s.name.endswith("_ids") and s.name != "reason", (a.name, s.name)


def test_volunteer_has_no_staff_tools(conn):
    from lacznik.ai.tools import schemas
    from lacznik.services import people
    vol = people.get_person(conn, pid(conn, "Kacper Mazur"))
    names = {s["function"]["name"] for s in schemas(["people", "operations", "logistics"], vol)}
    assert "swap_shift" not in names and "reserve_stock" not in names
    assert "create_task" in names and "situation" in names


def test_occupancy_number_must_come_from_the_human(conn):
    site = db.scalar(conn, "SELECT id FROM sites LIMIT 1")
    ctx = ToolContext(conn=conn, actor=staff(conn), request_text="W schronieniu jest teraz 131 osób", source="chat")
    ok = proposals.guard(ctx, "record_occupancy", {"site_id": site, "occupancy": 131, "reason": "report"})
    invented = proposals.guard(ctx, "record_occupancy", {"site_id": site, "occupancy": 140, "reason": "guess"})
    assert ok == [] and invented
    auto = ToolContext(conn=conn, actor=SYSTEM_ACTOR, request_text="131", source="autopilot")
    assert proposals.guard(auto, "record_occupancy", {"site_id": site, "occupancy": 131, "reason": "x"})


def test_offline_autopilot_applies_rule_fixes(conn):
    assert not llm.available("planner")  # no API keys in tests
    res = autopilot.cycle(conn, force=True)
    assert res["mode"] == "rules" and res["executed"] >= 4
    oleh = pid(conn, "Ołeh Kowalenko")
    assert oleh in {a["person_id"] for a in fat.shift(conn, shift_id(conn, "Punkt medyczny — noc"))["assigned"]}
    again = autopilot.cycle(conn, force=True)  # nothing is proposed twice
    assert again["proposals"] <= 1
    assert logbook.verify_chain(conn)["ok"]


def test_rule_plan_reserves_water_for_critical_site(conn):
    plan = rules.plan(conn, db.scalar(conn, "SELECT id FROM projects WHERE status = 'active'"))
    water = [p for p in plan if p["tool"] == "reserve_stock" and p["args"]["priority"] == 5]
    assert water and water[0]["args"]["qty"] > 0


def test_reporter_flags_bad_citations_and_numbers(conn, online, monkeypatch):
    project = db.scalar(conn, "SELECT id FROM projects WHERE status = 'active'")
    occ = db.row(conn, "SELECT id, text FROM log WHERE text LIKE 'Obłożenie%118/150%'")
    report = {"sentences": [
        {"text": "Schronienie A ma 118 osób na 150 miejsc.", "cites": [occ["id"]]},
        {"text": "Wszystko jest pod kontrolą.", "cites": [999999]},
        {"text": "Schronienie A ma 400 osób.", "cites": [occ["id"]]},
    ]}
    monkeypatch.setattr(llm, "chat", FakeLLM([], report=report))
    s = reporter.generate(conn, project, "pl")
    sent = s["sentences"]
    assert sent[0]["supported"] is True
    assert sent[1]["supported"] is False and sent[1]["cites"] == []
    assert sent[2]["supported"] is False and "400" in sent[2]["note"]


def test_rules_summary_cites_real_entries(conn):
    project = db.scalar(conn, "SELECT id FROM projects WHERE status = 'active'")
    s = reporter.generate(conn, project, "en", use_ai=False)
    ids = {r["id"] for r in db.rows(conn, "SELECT id FROM log")}
    assert s["method"] == "rules" and s["sentences"]
    assert all(c in ids for sent in s["sentences"] for c in sent["cites"])


def test_parse_native_and_text_tool_calls():
    content, calls = llm._parse_message({"content": "<think>x</think>ok", "tool_calls": [
        {"id": "a", "function": {"name": "situation", "arguments": "{}"}}]})
    assert content == "ok" and calls[0].name == "situation"
    content, calls = llm._parse_message({"content": 'Sure <tool_call>{"name": "list_people", "arguments": {"role": "volunteer"}}</tool_call>'})
    assert calls[0].name == "list_people" and calls[0].arguments == {"role": "volunteer"}
    assert llm.extract_json('```json\n{"a": 1}\n```') == {"a": 1}


def test_failover_to_next_model(monkeypatch):
    monkeypatch.setenv("LLM_PLANNER", "custom:first,ollama:second")
    monkeypatch.setenv("CUSTOM_BASE_URL", "http://unreachable.invalid/v1")
    monkeypatch.setenv("CUSTOM_API_KEY", "x")
    seen = []

    def fake_post(spec, body, timeout):
        seen.append(spec.label)
        if spec.provider == "custom":
            raise httpx.ConnectError("no route")
        return {"choices": [{"message": {"content": "hi"}}]}
    monkeypatch.setattr(llm, "_post", fake_post)
    c = llm.chat("planner", [{"role": "user", "content": "x"}])
    assert c.content == "hi" and c.model == "ollama:second"
    assert seen == ["custom:first", "ollama:second"]
    assert not llm._usable(llm.parse_spec("custom:first"))  # cooled down


def test_spec_parsing_keeps_colons_in_model_names():
    s = llm.parse_spec("ollama:qwen3.5:9b")
    assert s.provider == "ollama" and s.model == "qwen3.5:9b" and s.local


def test_cut_off_answer_is_retried_with_bigger_budget(monkeypatch):
    monkeypatch.setenv("LLM_PLANNER", "zai:glm-5.2")
    monkeypatch.setenv("ZAI_API_KEY", "x")
    budgets = []

    def fake_post(spec, body, timeout):
        budgets.append(body["max_tokens"])
        assert body["thinking"] == {"type": "disabled"}
        if body["max_tokens"] < 5000:
            return {"choices": [{"finish_reason": "length", "message": {"content": "I"}}]}
        return {"choices": [{"finish_reason": "stop", "message": {"content": "I will create the tasks now."}}]}
    monkeypatch.setattr(llm, "_post", fake_post)
    c = llm.chat("planner", [{"role": "user", "content": "x"}], max_tokens=4000)
    assert c.content == "I will create the tasks now." and budgets == [4000, 12000]


def test_model_that_refuses_disabled_thinking_gets_low_effort(monkeypatch):
    monkeypatch.setenv("LLM_PLANNER", "zai:glm-5.3")
    monkeypatch.setenv("ZAI_API_KEY", "x")
    bodies = []

    def fake_post(spec, body, timeout):
        bodies.append(body)
        if body.get("thinking", {}).get("type") == "disabled":
            raise llm.LLMError("HTTP 400: thinking.type disabled is not supported for this model")
        return {"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]}
    monkeypatch.setattr(llm, "_post", fake_post)
    assert llm.chat("planner", [{"role": "user", "content": "x"}]).content == "ok"
    assert bodies[-1]["thinking"] == {"type": "enabled"} and bodies[-1]["reasoning_effort"] == "low"


def test_verifiers_fall_back_to_zai_models_without_openrouter_key(monkeypatch):
    monkeypatch.setenv("LLM_OFFLINE_MODEL", "off")
    monkeypatch.setenv("LLM_OFFLINE_VERIFIER", "off")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("ZAI_API_KEY", "test-key")
    monkeypatch.setenv("LLM_VERIFIER_1", "openrouter:qwen/qwen3.8-27b")
    monkeypatch.setenv("LLM_PLANNER", "zai:glm-5.2")
    v1 = llm.chain("verifier_1")
    assert [s.label for s in v1] == ["openrouter:qwen/qwen3.8-27b", "zai:glm-5.2"] and v1[1].fallback == "planner"
    assert llm.available("verifier_1") and llm.chain("verifier_2") == []     # verifier 2 is retired
    # a local-only setup borrows the planner model as the last resort
    monkeypatch.delenv("ZAI_API_KEY")
    monkeypatch.setenv("LLM_PLANNER", "ollama:qwen3.5:9b")
    v1 = llm.chain("verifier_1")
    assert v1[-1].label == "ollama:qwen3.5:9b" and v1[-1].fallback == "planner"
    # an explicitly configured verifier is never replaced
    monkeypatch.setenv("LLM_VERIFIER_1", "ollama:gemma4:12b")
    assert [s.label for s in llm.chain("verifier_1")] == ["ollama:gemma4:12b"]


def test_project_has_many_supervisors_and_alerts_go_to_them(conn):
    from lacznik.services import notify
    from lacznik.services import projects as prj
    pid_ = db.scalar(conn, "SELECT id FROM projects WHERE status = 'active' ORDER BY id LIMIT 1")
    ewa, tomasz = pid(conn, "Ewa Zielińska"), pid(conn, "Tomasz Wójcik")
    prj.add_supervisor(conn, pid_, tomasz, staff(conn))
    assert {ewa, tomasz} <= {s["id"] for s in prj.supervisors(conn, pid_)}
    assert set(notify.supervisor_ids(conn, pid_)) == {s["id"] for s in prj.supervisors(conn, pid_)}
    with pytest.raises(Exception):
        prj.add_supervisor(conn, pid_, pid(conn, "Anna Kowalska"), staff(conn))     # volunteers cannot supervise
    prj.remove_supervisor(conn, pid_, ewa, staff(conn))
    with pytest.raises(Exception):
        prj.remove_supervisor(conn, pid_, tomasz, staff(conn))                      # never leave a project alone
    assert any(p["id"] == pid_ for p in prj.supervised_projects(conn, tomasz))


def test_two_roles_only_and_old_databases_are_migrated(conn):
    roles = {r["role"] for r in db.rows(conn, "SELECT DISTINCT role FROM people")}
    assert roles == {"supervisor", "volunteer"}
    # rebuild people the old way (admin/staff/volunteer) and migrate again
    sql = db.scalar(conn, "SELECT sql FROM sqlite_master WHERE name = 'people'")
    old = sql.replace("'supervisor','volunteer'", "'admin','staff','volunteer'").replace("CREATE TABLE people", "CREATE TABLE people_old", 1)
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(old)
    cols = ", ".join(r["name"] for r in conn.execute("PRAGMA table_info(people)"))
    sel = cols.replace("role", "CASE WHEN full_name = 'Ewa Zielińska' THEN 'admin' WHEN role = 'supervisor' THEN 'staff' ELSE role END")
    conn.execute(f"INSERT INTO people_old ({cols}) SELECT {sel} FROM people")
    conn.execute("DROP TABLE people")
    conn.execute("ALTER TABLE people_old RENAME TO people")
    conn.execute("PRAGMA foreign_keys = ON")
    assert db.scalar(conn, "SELECT role FROM people WHERE full_name = 'Ewa Zielińska'") == "admin"
    db.migrate(conn)
    assert db.scalar(conn, "SELECT role FROM people WHERE full_name = 'Ewa Zielińska'") == "supervisor"
    assert db.scalar(conn, "SELECT role FROM people WHERE full_name = 'Tomasz Wójcik'") == "supervisor"
    assert db.scalar(conn, "SELECT role FROM people WHERE full_name = 'Anna Kowalska'") == "volunteer"
    assert "'staff'" not in db.scalar(conn, "SELECT sql FROM sqlite_master WHERE name = 'people'")
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def _shift(conn, title, start_h, end_h, headcount=1, skill=None):
    from datetime import timedelta
    from lacznik.services import projects as prj
    now = db.utcnow()
    return fat.create_shift(conn, {"project_id": prj.default_project_id(conn), "title": title,
                                   "starts_at": db.ts(now + timedelta(hours=start_h)),
                                   "ends_at": db.ts(now + timedelta(hours=end_h)), "headcount": headcount,
                                   "required_skill_id": skill}, staff(conn))


def test_scheduled_shift_counts_as_worked_without_check_in(conn):
    kacper = pid(conn, "Kacper Mazur")
    before = fat.fatigue(conn, kacper)
    sid = _shift(conn, "Nocna ochrona", -9, 1)
    db.insert(conn, "shift_assignments", {"shift_id": sid, "person_id": kacper, "assigned_by": "test"})
    f = fat.fatigue(conn, kacper)
    assert f["on_duty"] and f["hours_24h"] >= before["hours_24h"] + 8.9
    assert fat.current_shift(conn, kacper) == sid
    # relieved without a replacement: the 9 h already worked stay counted, the shift becomes short
    fat.relieve(conn, kacper, staff(conn), reason="zmęczenie")
    assert db.scalar(conn, "SELECT status FROM shift_assignments WHERE shift_id = ? AND person_id = ?",
                     (sid, kacper)) == "cancelled"
    assert fat.fatigue(conn, kacper)["hours_24h"] >= before["hours_24h"] + 8.9
    assert not fat.fatigue(conn, kacper)["on_duty"]


def _idle_volunteer(conn):
    now = db.utcnow()
    for r in db.rows(conn, "SELECT id FROM people WHERE role = 'volunteer' AND active = 1 ORDER BY id"):
        if not fat._timeline(conn, r["id"], now) and not fat._worked(conn, r["id"], now, since_h=24):
            return r["id"]
    raise AssertionError("no idle volunteer in the seed")


def test_rest_rule_after_a_long_block(conn):
    jan = _idle_volunteer(conn)
    done = _shift(conn, "Długi dyżur", -9, -2)                 # 7 h block ended 2 h ago
    db.insert(conn, "shift_assignments", {"shift_id": done, "person_id": jan, "assigned_by": "test"})
    soon = fat.shift(conn, _shift(conn, "Za wcześnie", 1, 3))     # 3 h of rest only
    later = fat.shift(conn, _shift(conn, "Po odpoczynku", 7, 9))  # 9 h of rest
    assert "rest" in fat.check_assignment(conn, soon, jan)["violations"]
    assert "rest" not in fat.check_assignment(conn, later, jan)["violations"]


def test_decision_tree_fills_short_shifts_and_asks_for_more_volunteers(conn):
    from lacznik.services import projects as prj
    sid = _shift(conn, "Wydawanie posiłków", 1, 4, headcount=2)
    psych = db.scalar(conn, "SELECT id FROM skills WHERE code = 'radio'")
    rare = _shift(conn, "Łączność radiowa — nocna", 2, 6, headcount=4, skill=psych)
    plan = rules.plan(conn, prj.default_project_id(conn))
    fills = [x for x in plan if x["tool"] == "assign_shift" and x["args"]["shift_id"] == sid]
    assert len(fills) == 2 and len({x["args"]["person_id"] for x in fills}) == 2
    asks = [x for x in plan if x["tool"] == "notify_people" and "Łączność radiowa" in x["args"]["title"]]
    assert asks and asks[0]["args"]["title"].startswith("Potrzeba")
    from lacznik.services import notify
    assert set(asks[0]["args"]["person_ids"]) == set(notify.supervisor_ids(conn, prj.default_project_id(conn)))
    assert rare


def test_offline_mode_uses_local_ollama_before_rule_mode(monkeypatch):
    monkeypatch.setenv("ZAI_API_KEY", "k")
    monkeypatch.setenv("LLM_PLANNER", "zai:glm-5.2")
    monkeypatch.setenv("LLM_VERIFIER_1", "openrouter:qwen/qwen3.8-27b")
    for var in ("LLM_OFFLINE_MODEL", "LLM_OFFLINE_VERIFIER", "OLLAMA_API_KEY", "OLLAMA_BASE_URL", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    planner = llm.chain("planner")
    assert [s.label for s in planner] == ["zai:glm-5.2", "ollama:qwen3:8b"]
    assert planner[-1].local and planner[-1].fallback == "offline"
    # no OpenRouter key: the verifier borrows the planner's model (marked as a fallback), then the local one
    assert [s.label for s in llm.chain("verifier_1")] == ["openrouter:qwen/qwen3.8-27b", "zai:glm-5.2", "ollama:qwen3:8b"]
    assert [s.label for s in llm.chain("reporter")] == ["zai:glm-5.2", "ollama:qwen3:8b"]     # reports: GLM from Z.ai
    # Ollama needs no key; OLLAMA_API_KEY is sent when set (server behind a proxy or other auth)
    assert planner[-1].api_key == "ollama"
    monkeypatch.setenv("OLLAMA_API_KEY", "secret-ollama")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://10.0.0.5:11434/v1")
    off = llm.chain("planner")[-1]
    assert off.api_key == "secret-ollama" and off.base_url == "http://10.0.0.5:11434/v1"
    # thinking off for local Qwen3 via the OpenAI-compatible field, plain request as the fallback
    assert llm._reasoning_variants(off) == [{"reasoning_effort": "none"}, {}]
    # cloud switched off (demo "no cloud" button): only the local model is usable, then rules
    llm.set_force_offline(True)
    try:
        assert [s.label for s in llm.chain("planner") if llm._usable(s)] == ["ollama:qwen3:8b"]
    finally:
        llm.set_force_offline(False)
    monkeypatch.setenv("LLM_OFFLINE_MODEL", "off")
    assert all(not s.local for s in llm.chain("planner"))


def test_autopilot_falls_back_to_rules_when_every_model_fails(conn, monkeypatch):
    monkeypatch.setattr(llm, "available", lambda role: True)

    def down(*a, **k):
        raise llm.AllModelsDown("cloud and local unreachable")
    monkeypatch.setattr(llm, "chat", down)
    res = autopilot.cycle(conn, force=True)
    assert res["mode"] == "rules" and res["executed"] >= 4      # the rule planner still did the work


def test_health_data_is_refused_and_on_behalf_tools_need_a_supervisor_in_chat(conn):
    from lacznik.ai.tools import ToolContext as TC
    from lacznik.services.people import SYSTEM_ACTOR
    args = {"full_name": "Test Osoba", "reason": "x"}
    chat_sup = TC(conn=conn, actor=staff(conn), project_id=2, run_id="r1", source="chat", request_text="dodaj")
    assert proposals.guard(chat_sup, "create_person", {**args, "blood_type": "A Rh+"})        # health data refused
    assert proposals.guard(chat_sup, "create_person", args) == []
    auto = TC(conn=conn, actor=SYSTEM_ACTOR, project_id=2, run_id="r2", source="autopilot", request_text="cycle")
    assert proposals.guard(auto, "create_person", args)                                        # never the autopilot
    vol = TC(conn=conn, actor=staff(conn, "Anna Kowalska"), project_id=2, run_id="r3", source="chat", request_text="x")
    assert proposals.guard(vol, "grant_skill", {"person_id": pid(conn, "Anna Kowalska"), "skill_code": "radio",
                                               "reason": "x"})                                # volunteers cannot
    assert proposals.guard(chat_sup, "enroll_training", {"training_id": 999, "person_ids": [1], "reason": "x"})


def test_every_write_tool_has_translated_descriptions():
    from lacznik.ai.tools import REGISTRY
    from lacznik.i18n_ui import UI
    from lacznik.i18n import T
    import inspect
    for tl in REGISTRY.values():
        if tl.kind != "write":
            continue
        src = inspect.getsource(tl.describe) if tl.describe else ""
        for key in __import__("re").findall(r't\("(p_[a-z_]+)"', src):
            if key.endswith("_"):   # key built at runtime, e.g. "p_supervisor_" + add/remove
                assert sum(k.startswith(key) for k in UI) >= 2, (tl.name, key)
            else:
                assert key in UI or key in T, (tl.name, key)
        assert tl.description.startswith("PROPOSE"), tl.name


def test_new_training_enrolment_and_results_in_one_plan(conn, online, monkeypatch):
    title = "Kopanie — szkolenie praktyczne"
    intent = act(("schedule_training", {"title": title, "skill": "digging", "starts_in_hours": 8}),
                 ("enroll_training", {"training": title, "people": ["Kacper Mazur", "Zofia Krawczyk", "Jan Pawlak"]}),
                 ("record_training_result", {"training": title, "person": "Kacper Mazur", "result": "passed"}),
                 ("record_training_result", {"training": title, "person": "Jan Pawlak", "result": "passed"}), lang="en")
    monkeypatch.setattr(llm, "chat", FakeLLM(intent))
    res = pipeline.run(conn, "create a new training for digging, enrol Kacper, Zofia and Jan, mark Kacper and Jan "
                             "as passed", staff(conn))
    assert [p["status"] for p in res["proposals"]] == ["executed"] * 4, res["answer"]
    tr = db.row(conn, "SELECT t.id, s.code FROM trainings t JOIN skills s ON s.id = t.skill_id WHERE t.title = ?", (title,))
    assert tr["code"] == "digging"                                   # digging is not "sandbags"
    from lacznik.services import people as ppl
    dig = db.scalar(conn, "SELECT id FROM skills WHERE code = 'digging'")
    assert ppl.skill_level(conn, pid(conn, "Kacper Mazur"), dig) == 1 and ppl.skill_level(conn, pid(conn, "Jan Pawlak"), dig) == 1
    assert db.scalar(conn, "SELECT COUNT(*) FROM training_enrollments WHERE training_id = ?", (tr["id"],)) == 3


def test_training_with_a_skill_missing_from_the_catalog(conn, online, monkeypatch):
    monkeypatch.setattr(llm, "chat", FakeLLM(act(("schedule_training", {"title": "Piła spalinowa", "skill": "chainsaw"}))))
    res = pipeline.run(conn, "szkolenie z piły spalinowej", staff(conn))
    assert res["proposals"][0]["status"] == "executed" and "chainsaw" in res["answer"]
    assert db.scalar(conn, "SELECT skill_id FROM trainings WHERE title = 'Piła spalinowa'") is None
    # and the supervisor can add the skill through the chat, then use it in the same message
    monkeypatch.setattr(llm, "chat", FakeLLM(act(("create_skill", {"name": "Piła spalinowa", "category": "technical"}),
                                                 ("grant_skill", {"person": "Jan Pawlak", "skill": "Piła spalinowa"}))))
    res = pipeline.run(conn, "dodaj umiejętność piła spalinowa i nadaj ją Janowi", staff(conn))
    assert [p["status"] for p in res["proposals"]] == ["executed", "executed"], res["answer"]
    from lacznik.services import people as ppl
    assert ppl.skill_level(conn, pid(conn, "Jan Pawlak"), db.scalar(conn, "SELECT id FROM skills WHERE code = 'pila_spalinova'")) == 1


def test_the_chat_remembers_what_was_said_and_done(conn, online, monkeypatch):
    from lacznik.services import people as ppl
    ppl.create_person(conn, {"full_name": "Anna Nowak", "role": "volunteer"}, staff(conn))
    task = db.row(conn, "SELECT id, title FROM tasks WHERE status = 'open' ORDER BY id LIMIT 1")
    first = FakeLLM(act(("assign_task", {"task": f"task #{task['id']}", "person": "Anna"})))
    monkeypatch.setattr(llm, "chat", first)
    pipeline.run(conn, "Daj to zadanie Annie", staff(conn), session_id="web-mem")
    # the answer to the question goes with what it was about
    second = FakeLLM(act(("assign_task", {"task": f"task #{task['id']}", "person": "Anna Kowalska"})))
    monkeypatch.setattr(llm, "chat", second)
    res = pipeline.run(conn, "Kowalska", staff(conn), session_id="web-mem")
    prompt = second.prompts[0]
    assert "Daj to zadanie Annie" in prompt and "assign_task" in prompt and "Anna Nowak" in prompt
    assert res["proposals"] and res["proposals"][0]["tool"] == "assign_task"
    third = FakeLLM({"language": "pl", "kind": "chat", "reply": "ok"})
    monkeypatch.setattr(llm, "chat", third)
    pipeline.run(conn, "dzięki", staff(conn), session_id="web-mem")
    assert f"#{res['proposals'][0]['id']}" in third.prompts[0]          # what was done is remembered too


# ---------------------------------------------------------------- a supervisor's own commands and follow-ups
def test_a_command_runs_at_once_and_the_gap_is_asked_as_a_follow_up(conn, online, monkeypatch):
    db.set_setting(conn, "autonomy", "manual")               # even in manual mode: the supervisor decided
    sid = shift_id(conn, MED_NIGHT)
    anna = pid(conn, "Anna Kowalska")
    monkeypatch.setattr(llm, "chat", FakeLLM(act(("relieve_person", {"person": "Anna Kowalska"}))))
    res = pipeline.run(conn, "Zwolnij Annę", staff(conn), session_id="web-cmd")
    cmd, *rest = res["proposals"]
    assert cmd["tool"] == "unassign_shift" and cmd["status"] == "executed" and cmd["origin"] == "human"
    assert anna not in _on_shift(conn, sid)
    fill = next(p for p in rest if p["tool"] == "assign_shift")
    assert fill["status"] == "pending" and fill["origin"] == "suggestion" and "/100" in fill["why"]
    assert "priorytet" in fill["why"] and "„tak”" in res["answer"]
    # "tak" in the same chat runs the suggestion
    monkeypatch.setattr(llm, "chat", FakeLLM(act(("confirm", {"answer": "yes"}))))
    yes = pipeline.run(conn, "tak", staff(conn), session_id="web-cmd")
    assert proposals.get(conn, fill["id"])["status"] == "executed", yes["answer"]
    assert len(_on_shift(conn, sid)) == fat.shift(conn, sid)["headcount"]


def test_nobody_free_means_a_move_from_a_less_important_position(conn):
    from lacznik.services import people as ppl
    idle = _idle_volunteer(conn)
    ppl.grant_skill(conn, idle, db.scalar(conn, "SELECT id FROM skills WHERE code = 'first_aid'"), staff(conn), level=2)
    low = _shift(conn, "Sortowanie darów", -0.5, 3)
    db.insert(conn, "shift_assignments", {"shift_id": low, "person_id": idle, "assigned_by": "test"})
    high = _shift(conn, "Punkt medyczny — pilny", -0.5, 3, skill=db.scalar(conn, "SELECT id FROM skills WHERE code = 'first_aid'"))
    mv = decide.move_candidate(conn, fat.shift(conn, high), "pl", set())
    assert mv and mv["person_id"] == idle and mv["from_shift"] == low
    p_high, _ = decide.shift_priority(conn, fat.shift(conn, high), "pl")
    p_low, _ = decide.shift_priority(conn, fat.shift(conn, low), "pl")
    assert p_high - p_low >= decide.MOVE_MARGIN and "Sortowanie darów" in mv["why"]


def test_parser_reads_release_and_yes(conn):
    res = pipeline.run(conn, "Zwolnij Annę Kowalską", staff(conn), session_id="web-offline")
    cmd = res["proposals"][0]
    assert cmd["tool"] == "unassign_shift" and cmd["status"] == "executed"
    fill = next(p for p in res["proposals"] if p["origin"] == "suggestion")
    yes = pipeline.run(conn, "tak", staff(conn), session_id="web-offline")
    assert proposals.get(conn, fill["id"])["status"] == "executed", yes["answer"]


def test_the_full_onboarding_training_and_new_place_request(conn, online, monkeypatch):
    """The user's real request: three new interpreters, a digging training they pass, and grave digging at a place
    that is not an active incident. Expected: a new incident (project) for the place, the task in it, the three
    people as a team on a shift, interpreter skills per language."""
    names = ["Jakub Oleksiak", "Esat Yaman", "Zofia Gorzeba"]
    task = "Dig graves near The Tide Warsaw"
    intent = act(*[("create_person", {"full_name": n, "skills": [{"skill": "interpreter", "level": 3}],
                                      "languages": ["pl", "en", "ru", "uk"]}) for n in names],
                 ("schedule_training", {"skill": "digging", "title": "Digging training"}),
                 ("enroll_training", {"training": "Digging training", "people": names}),
                 *[("record_training_result", {"training": "Digging training", "person": n, "result": "passed"})
                   for n in names],
                 ("create_task", {"title": task, "description": "Graves for casualties from the ruins.", "skill": "digging",
                                  "severity": 4, "place": "The Tide, Warsaw"}),
                 *[("assign_task", {"task": task, "person": n}) for n in names], lang="en")
    monkeypatch.setattr(llm, "chat", FakeLLM(intent))
    before = db.scalar(conn, "SELECT COUNT(*) FROM projects WHERE status = 'active'")
    res = pipeline.run(conn, "onboard 3 interpreters, digging training, dig graves near The Tide", staff(conn),
                       session_id="web-full")
    assert {p["status"] for p in res["proposals"]} == {"executed"}, res["answer"]
    proj = db.row(conn, "SELECT * FROM projects WHERE area = 'The Tide, Warsaw' AND status = 'active'")
    assert proj and db.scalar(conn, "SELECT COUNT(*) FROM projects WHERE status = 'active'") == before + 1
    t_row = db.row(conn, "SELECT * FROM tasks WHERE title = ?", (task,))
    assert t_row["project_id"] == proj["id"] and t_row["assignee_id"] == pid(conn, "Jakub Oleksiak")
    shift = db.row(conn, "SELECT * FROM shifts WHERE project_id = ? AND title LIKE 'Zespół:%'", (proj["id"],))
    assert shift["headcount"] == 3 and len(_on_shift(conn, shift["id"])) == 3
    from lacznik.services import people as ppl
    for n in names:
        codes = {s["code"] for s in ppl.person_skills(conn, pid(conn, n))}
        assert {"interpreter_en", "interpreter_ru", "interpreter_uk", "digging"} <= codes, (n, codes)
    assert "interpreter_uk" not in res["answer"] or res["answer"].count("catalog only has") == 0
    assert db.get_setting(conn, "session_project:web-full") == str(proj["id"])    # the chat follows the new incident


def test_work_at_a_known_place_stays_in_its_incident(conn, online, monkeypatch):
    current = db.scalar(conn, "SELECT id FROM projects WHERE status = 'active' ORDER BY id LIMIT 1")
    area = db.scalar(conn, "SELECT area FROM projects WHERE id = ?", (current,))
    monkeypatch.setattr(llm, "chat", FakeLLM(act(("create_task", {"title": "Rozdać koce", "severity": 3, "place": area}))))
    before = db.scalar(conn, "SELECT COUNT(*) FROM projects")
    res = pipeline.run(conn, f"rozdajcie koce, {area}", staff(conn))
    assert res["proposals"][0]["status"] == "executed"
    assert db.scalar(conn, "SELECT COUNT(*) FROM projects") == before
    assert db.scalar(conn, "SELECT project_id FROM tasks WHERE title = 'Rozdać koce'") == current
