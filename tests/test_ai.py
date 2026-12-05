"""AI layer with a scripted fake model: agents, guard, verifiers, policy, rules, reporter, LLM client."""
from __future__ import annotations

import httpx
import pytest

from lacznik import db, logbook
from lacznik.ai import agents, autopilot, llm, proposals, reporter, rules
from lacznik.ai.tools import ToolContext
from lacznik.services import fatigue as fat
from lacznik.services.people import SYSTEM_ACTOR

from .conftest import FakeLLM, pid, shift_id, staff, tool_call


def _swap_script(conn, to_name="Ołeh Kowalenko"):
    sid = shift_id(conn, "Punkt medyczny — noc")
    args = {"shift_id": sid, "from_person_id": pid(conn, "Anna Kowalska"), "to_person_id": pid(conn, to_name),
            "reason": "Anna exceeds 12 h in 24 h; replacement is rested with first aid."}
    return [
        lambda m: llm.Completion("", [tool_call("situation", {})], "fake", 1),
        lambda m: llm.Completion("", [tool_call("shift_candidates", {"shift_id": sid}, "c2")], "fake", 1),
        lambda m: llm.Completion("", [tool_call("swap_shift", args, "c3")], "fake", 1),
        lambda m: llm.Completion("Anna przekroczy limit; proponuję zamianę.", [], "fake", 1),
    ]


@pytest.fixture()
def online(monkeypatch):
    monkeypatch.setattr(llm, "available", lambda role: True)


def test_agent_swap_verified_and_executed(conn, online, monkeypatch):
    fake = FakeLLM(_swap_script(conn))
    monkeypatch.setattr(llm, "chat", fake)
    events = []
    res = agents.run(conn, "Kto jest zmęczony?", staff(conn), on_event=events.append)
    assert res["mode"] == "ai" and res["agents"] == ["people"]
    p = res["proposals"][0]
    assert p["tool"] == "swap_shift" and p["status"] == "executed"
    assert {v["verifier"] for v in p["verdicts"]} == {"verifier_1", "verifier_2"}
    assert pid(conn, "Ołeh Kowalenko") in {a["person_id"] for a in fat.shift(conn, shift_id(conn, "Punkt medyczny — noc"))["assigned"]}
    assert "✅" in res["answer"]
    assert any(e["type"] == "verify" for e in events)
    assert logbook.verify_chain(conn)["ok"]


def test_one_rejection_waits_for_human_then_human_approves(conn, online, monkeypatch):
    fake = FakeLLM(_swap_script(conn), verdicts={"verifier_2": "reject"})
    monkeypatch.setattr(llm, "chat", fake)
    res = agents.run(conn, "Popraw dyżury", staff(conn))
    p = [x for x in res["proposals"] if x["tool"] == "swap_shift"][0]
    assert p["status"] == "pending"
    done = proposals.approve(conn, p["id"], staff(conn))
    assert done["status"] == "executed"


def test_both_reject_means_rejected(conn, online, monkeypatch):
    fake = FakeLLM(_swap_script(conn), verdicts={"verifier_1": "reject", "verifier_2": "reject"})
    monkeypatch.setattr(llm, "chat", fake)
    res = agents.run(conn, "Popraw dyżury", staff(conn))
    first = min(res["proposals"], key=lambda p: p["id"])
    assert first["status"] == "rejected"


def test_guard_blocks_unqualified_replacement_even_if_models_approve(conn, online, monkeypatch):
    fake = FakeLLM(_swap_script(conn, to_name="Julia Adamczyk"))
    monkeypatch.setattr(llm, "chat", fake)
    res = agents.run(conn, "Zamień Annę na Julię", staff(conn))
    p = res["proposals"][0]
    assert p["status"] == "blocked" and p["guard"]
    assert pid(conn, "Anna Kowalska") in {a["person_id"] for a in fat.shift(conn, shift_id(conn, "Punkt medyczny — noc"))["assigned"]}


def test_high_risk_always_waits(conn, online, monkeypatch):
    shelter = db.scalar(conn, "SELECT id FROM shelters WHERE id NOT IN (SELECT shelter_id FROM sites "
                              "WHERE shelter_id IS NOT NULL) LIMIT 1")
    script = [lambda m: llm.Completion("", [tool_call("activate_shelter", {"shelter_id": shelter, "capacity": 60,
                                                                          "reason": "overflow"})], "fake", 1),
              lambda m: llm.Completion("Proponuję nowe miejsce.", [], "fake", 1)]
    monkeypatch.setattr(llm, "chat", FakeLLM(script, router=("operations",)))
    res = agents.run(conn, "Otwórz nowe miejsce", staff(conn))
    assert res["proposals"][0]["status"] == "pending"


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


def test_models_down_midway_falls_back_to_rules(conn, online, monkeypatch):
    def broken(*a, **k):
        raise llm.AllModelsDown("network")
    monkeypatch.setattr(llm, "chat", broken)
    res = agents.run(conn, "Status?", staff(conn))
    assert res["mode"] == "rules" and "Tryb reguł" in res["answer"]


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


# ---------------------------------------------------------------- LLM client
def test_parse_native_and_text_tool_calls():
    content, calls = llm._parse_message({"content": "<think>x</think>ok", "tool_calls": [
        {"id": "a", "function": {"name": "situation", "arguments": "{}"}}]})
    assert content == "ok" and calls[0].name == "situation"
    content, calls = llm._parse_message({"content": 'Sure <tool_call>{"name": "list_people", "arguments": {"role": "staff"}}</tool_call>'})
    assert calls[0].name == "list_people" and calls[0].arguments == {"role": "staff"}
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


# ---------------------------------------------------------------- thinking models and truncation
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


def test_incident_reports_route_to_operations_and_people():
    text = "we need min 10 volunteers to help with a fire near Warsaw, buildings have collapsed"
    assert agents._route_keywords(text) == ["operations", "people"]
    assert agents._route_keywords("Pożar w bloku, potrzebni ludzie") == ["operations", "people"]


def test_fire_report_creates_task_and_calls_out_volunteers(conn, online, monkeypatch):
    ops = [lambda m: llm.Completion("", [tool_call("create_task", {
              "title": "Pożar 2 budynków — przeszukanie gruzowiska", "severity": 5, "people_affected": 200,
              "vulnerable": True, "description": "~200 osób (niepotwierdzone), 187 ewakuowanych",
              "reason": "user reported a fire with partial collapse"})], "fake", 1),
           lambda m: llm.Completion("Zgłoszenie zapisane jako zadanie.", [], "fake", 1)]
    ppl_steps = [lambda m: llm.Completion("", [tool_call("call_out_volunteers", {
                    "title": "Wsparcie przy gruzowisku", "count": 10, "location": "okolice The Tide",
                    "starts_in_hours": 0, "duration_h": 4, "reason": "user needs at least 10 volunteers"},
                    "c9")], "fake", 1),
                 lambda m: llm.Completion("Wzywam wolontariuszy.", [], "fake", 1)]
    fake = FakeLLM(ops + ppl_steps, router=("operations", "people"))
    monkeypatch.setattr(llm, "chat", fake)
    res = agents.run(conn, "we need min 10 volunteers to help with a fire, buildings collapsed", staff(conn))
    by_tool = {p["tool"]: p for p in res["proposals"]}
    assert by_tool["create_task"]["status"] == "executed"
    call = by_tool["call_out_volunteers"]
    assert call["status"] == "executed", call
    sh = db.row(conn, "SELECT * FROM shifts WHERE title LIKE 'Wsparcie przy gruzowisku%'")
    assert sh["headcount"] == 10
    assigned = db.scalar(conn, "SELECT COUNT(*) FROM shift_assignments WHERE shift_id = ? AND status = 'assigned'",
                         (sh["id"],))
    assert 1 <= assigned <= 10
    for row in db.rows(conn, "SELECT person_id FROM shift_assignments WHERE shift_id = ?", (sh["id"],)):
        assert fat.fatigue(conn, row["person_id"])["level"] != "red"  # nobody exhausted was called
    assert logbook.verify_chain(conn)["ok"]
