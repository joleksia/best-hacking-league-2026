"""Steps 7-8: the model layer with a fake model. Checks that code, not the model, decides what happens (TREE 2, 9)."""
import json
from datetime import datetime

import pytest

from v2 import approvals, clock, db, seed
from v2.ai import llm, planner, router

NOW = datetime(2026, 12, 6, 12, 0, 0)


class FakeModel:
    """Answers by prompt type; each handler gets (system, user) and returns a dict (sent as JSON) or a string."""
    def __init__(self):
        self.handlers = {}
        self.calls = []
        self.messages = []
        self.up = True

    def kind(self, system):
        for key, marker in (("router", "You are the interpreter"), ("answer", "You answer questions"),
                            ("report", "free-text report"), ("translate", "Translate each line"),
                            ("planner", "You plan big goals"), ("verifier", "You check a plan")):
            if marker in system:
                return key
        raise AssertionError(system[:80])

    def chat(self, role, messages, tools=None, json_mode=False, temperature=0.2, max_tokens=4000):
        if not self.up:
            raise llm.AllModelsDown("down")
        k = self.kind(messages[0]["content"])
        self.calls.append((k, role, messages[0]["content"], messages[-1]["content"]))
        self.messages.append(messages)
        h = self.handlers.get(k)
        if h is None and k == "translate":
            out = {"lines": [f"PL: {x}" for x in json.loads(messages[-1]["content"])]}
        else:
            out = h(messages[0]["content"], messages[-1]["content"])
        content = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
        return llm.Completion(content, [], f"fake:{role}", 1)

    def count(self, k):
        return sum(1 for c in self.calls if c[0] == k)


@pytest.fixture
def env(tmp_path, monkeypatch):
    clock.set_now(NOW)
    conn = db.connect(tmp_path / "a.db")
    ids = seed.seed(conn, NOW)
    fake = FakeModel()
    monkeypatch.setattr(llm, "chat", fake.chat)
    monkeypatch.setattr(llm, "available", lambda role: fake.up)
    person = lambda key: dict(conn.execute("SELECT * FROM people WHERE id = ?", (ids[key],)).fetchone())
    yield conn, ids, fake, person
    clock.set_now(None)


def route(**r):
    return lambda s, u: {"lang": "pl", "english": "x", **r}


def duty(conn, pid):
    return conn.execute("SELECT duty FROM people WHERE id = ?", (pid,)).fetchone()[0]


# ---------------------------------------------------------------- goals
def test_command_by_name_runs_the_recipe_and_translates(env):
    conn, ids, fake, person = env
    fake.handlers["router"] = route(kind="goal", recipe="release", args={"person_ids": ["Martę Nowak", "Marta"]})
    fake.handlers["router"] = route(kind="goal", recipe="release", args={"person_ids": ["Marta"]})
    out = router.handle(conn, person("ewa"), "zwolnij Martę", "pl")
    assert out["kind"] == "done" and duty(conn, ids["marta"]) == "resting"
    assert out["lines"][0].startswith("PL: Marta Nowak released")
    assert "Message (pl): x -> goal release" in conn.execute("SELECT text FROM log WHERE kind = 'assistant'").fetchone()[0]


def test_router_prompt_lists_recipes_first_with_their_rules(env):
    conn, ids, fake, person = env
    fake.handlers["router"] = route(kind="question")
    fake.handlers["answer"] = lambda s, u: "ok"
    router.handle(conn, person("ewa"), "?", "pl")
    system = fake.calls[0][2]
    assert system.index("- release(") < system.index("Atomic tools")
    assert "unassign from every task" in system and "Powódź Nysa (flood): Punkt medyczny w szkole" in system


def test_ambiguous_name_asks_instead_of_acting(env):
    conn, ids, fake, person = env
    fake.handlers["router"] = route(kind="goal", recipe="release", args={"person_ids": ["Ma"]})
    out = router.handle(conn, person("ewa"), "zwolnij Ma", "en")
    assert out["kind"] == "unclear" and "Which person" in out["lines"][0]
    assert duty(conn, ids["marta"]) == "on"


def test_unknown_tool_or_missing_argument_changes_nothing(env):
    conn, ids, fake, person = env
    fake.handlers["router"] = route(kind="goal", recipe="drop_database", args={})
    assert router.handle(conn, person("ewa"), "x", "en")["kind"] == "unclear"
    fake.handlers["router"] = route(kind="goal", recipe="assign_to_task", args={"person_id": "Jan"})
    out = router.handle(conn, person("ewa"), "x", "en")
    assert out["kind"] == "unclear" and "task_id" in out["lines"][0]


def test_big_change_comes_back_for_confirmation(env):
    conn, ids, fake, person = env
    fake.handlers["router"] = route(kind="goal", recipe="delete_incident", args={"incident_id": "Nysa"})
    out = router.handle(conn, person("ewa"), "usuń projekt Nysa", "en")
    assert out["kind"] == "confirm" and out["args"] == {"incident_id": ids["incident"]}
    assert conn.execute("SELECT COUNT(*) FROM incidents WHERE id = ?", (ids["incident"],)).fetchone()[0] == 1
    fake.handlers["router"] = route(kind="goal", recipe="delete_incident", args={"incident_id": "Nysa"}, force=True)
    assert router.handle(conn, person("ewa"), "usuń projekt Nysa, wymuś", "en")["kind"] == "done"


def test_volunteer_cannot_command_others(env):
    conn, ids, fake, person = env
    fake.handlers["router"] = route(kind="goal", recipe="close_incident", args={"incident_id": "Nysa"})
    assert router.handle(conn, person("anna"), "zamknij projekt", "en")["kind"] == "forbidden"
    fake.handlers["router"] = route(kind="goal", recipe="release", args={"person_ids": ["Marta"]})
    out = router.handle(conn, person("anna"), "zwolnij Martę", "en")
    assert out["kind"] == "error" and duty(conn, ids["marta"]) == "on"


# ---------------------------------------------------------------- questions and reports
def test_question_is_answered_from_the_state(env):
    conn, ids, fake, person = env
    fake.handlers["router"] = route(kind="question")
    fake.handlers["answer"] = lambda s, u: "Marta Nowak (125 %)."
    out = router.handle(conn, person("ewa"), "kto jest najbardziej zmęczony?", "pl")
    assert out["lines"] == ["Marta Nowak (125 %)."]
    system = next(c[2] for c in fake.calls if c[0] == "answer")
    assert "Marta Nowak 125%" in system and "BELOW MINIMUM" in system and "+48" not in system   # no phone numbers


def test_answer_speaks_to_the_person_who_asks(env):
    """Asked by Piotr, the state marks Piotr's own entries (YOU) by id, so the model says "you", not "Piotr is tired"."""
    conn, ids, fake, person = env
    fake.handlers["router"] = route(kind="question")
    fake.handlers["answer"] = lambda s, u: "ok"
    router.handle(conn, person("piotr"), "who is tired?", "en")
    system = next(c[2] for c in fake.calls if c[0] == "answer")
    assert f"You are talking to: Piotr Kamiński (id {ids['piotr']}" in system and "Piotr Kamiński (YOU)" in system
    assert "Marta Nowak (YOU)" not in system and 'Speak to them as "you"' in system
    router_system = next(c[2] for c in fake.calls if c[0] == "router")
    assert f"Piotr Kamiński (id {ids['piotr']}), volunteer" in router_system


def test_same_name_is_told_apart_by_id(env):
    conn, ids, fake, person = env
    conn.execute("INSERT INTO people(name, phone, role, duty, active) VALUES ('Piotr Kamiński', '+48 500 000 999', 'volunteer', 'on', 1)")
    fake.handlers["router"] = route(kind="question")
    fake.handlers["answer"] = lambda s, u: "ok"
    router.handle(conn, person("piotr"), "who is tired?", "en")
    system = next(c[2] for c in fake.calls if c[0] == "answer")
    assert system.count("Piotr Kamiński (YOU)") >= 1 and "Piotr Kamiński 0%" in system   # the namesake is not "you"


def test_earlier_exchanges_go_with_the_message(env):
    conn, ids, fake, person = env
    fake.handlers["router"] = route(kind="question")
    fake.handlers["answer"] = lambda s, u: "ok"
    hist = [{"text": "how is Marta?", "lines": ["Marta is at 125 %."]}]
    router.handle(conn, person("ewa"), "and Anna?", "en", history=hist)
    for msgs in fake.messages[:2]:
        assert [m["role"] for m in msgs] == ["system", "user", "assistant", "user"]
        assert msgs[1]["content"] == "how is Marta?" and msgs[-1]["content"] == "and Anna?"


def test_urgent_report_alerts_and_queues(env):
    conn, ids, fake, person = env
    fake.handlers["report"] = lambda s, u: {"summary": "Water is entering the school basement.", "importance": "urgent",
                                            "suggested_action": "Move people to the first floor."}
    out = router.report(conn, person("anna"), ids["incident"], "Woda wlewa się do piwnicy szkoły!")
    assert out["importance"] == "urgent"
    assert conn.execute("SELECT COUNT(*) FROM alerts WHERE level = 'critical' AND text LIKE '%basement%'").fetchone()[0]
    a = conn.execute("SELECT summary FROM approvals WHERE kind = 'report'").fetchone()[0]
    assert "Suggested: Move people" in a
    note = conn.execute("SELECT importance, original FROM incident_notes").fetchone()
    assert note["importance"] == "urgent" and note["original"].startswith("Woda")


def test_without_a_model_reports_are_kept_and_commands_are_not_guessed(env):
    conn, ids, fake, person = env
    fake.up = False
    out = router.handle(conn, person("ewa"), "zwolnij Martę", "pl")
    assert out["kind"] == "no_model" and duty(conn, ids["marta"]) == "on"
    router.report(conn, person("anna"), ids["incident"], "Kuchnia wydała 120 posiłków.")
    assert conn.execute("SELECT importance FROM incident_notes").fetchone()[0] == "info"


# ---------------------------------------------------------------- big goals (TREE 9)
NIGHT = [{"recipe": "task_create", "args": {"title": "Nocna zmiana medyczna", "type": "ongoing", "skill": "first aid"},
          "why": "a separate night task"},
         {"recipe": "assign_to_task", "args": {"person_id": "Natalia", "task_id": "Nocna zmiana medyczna"},
          "why": "Natalia is fresh and has first aid"}]


def test_clean_plan_runs_in_autopilot(env):
    conn, ids, fake, person = env
    fake.handlers["router"] = route(kind="big_goal", english="prepare the night medical shift")
    fake.handlers["planner"] = lambda s, u: {"steps": NIGHT}
    fake.handlers["verifier"] = lambda s, u: {"verdicts": [{"step": 1, "verdict": "ok"}, {"step": 2, "verdict": "ok"}],
                                              "missing": []}
    out = router.handle(conn, person("ewa"), "przygotuj nocną zmianę medyczną", "pl")
    assert out["kind"] == "plan_done"
    tid = conn.execute("SELECT id FROM tasks WHERE title = 'Nocna zmiana medyczna'").fetchone()[0]
    assert conn.execute("SELECT person_id FROM assignments WHERE task_id = ? AND ended_at IS NULL", (tid,)).fetchone()[0] \
        == ids["natalia"]
    verifier_prompt = next(c[2] for c in fake.calls if c[0] == "verifier")
    assert "-> OK: " in verifier_prompt and "Natalia Jabłońska" in verifier_prompt     # dry-run results shown
    assert next(c[1] for c in fake.calls if c[0] == "verifier") == "verifier"


def test_plan_waits_in_manual_mode_and_approval_runs_it(env):
    conn, ids, fake, person = env
    db.set_rule(conn, "autonomy", "manual")
    fake.handlers["planner"] = lambda s, u: {"steps": NIGHT}
    fake.handlers["verifier"] = lambda s, u: {"verdicts": [], "missing": []}
    out = planner.plan(conn, person("ewa"), "x", "prepare the night medical shift", "en")
    assert out["kind"] == "plan_queued"
    assert conn.execute("SELECT COUNT(*) FROM tasks WHERE title = 'Nocna zmiana medyczna'").fetchone()[0] == 0  # dry run only
    res = approvals.decide(conn, person("ewa"), out["approval_id"], True)
    assert res["status"] == "approved"
    assert conn.execute("SELECT COUNT(*) FROM tasks WHERE title = 'Nocna zmiana medyczna'").fetchone()[0] == 1


def test_verifier_objection_makes_the_planner_revise(env):
    conn, ids, fake, person = env
    bad = [dict(NIGHT[0]), {"recipe": "assign_to_task", "args": {"person_id": "Marta", "task_id": "Nocna zmiana medyczna"},
                            "why": "Marta is the best medic"}]
    plans = iter([{"steps": bad}, {"steps": NIGHT}])
    fake.handlers["planner"] = lambda s, u: next(plans)
    verdicts = iter([{"verdicts": [{"step": 2, "verdict": "change", "reason": "Marta is at 125 %"}], "missing": []},
                     {"verdicts": [], "missing": []}])
    fake.handlers["verifier"] = lambda s, u: next(verdicts)
    out = planner.plan(conn, person("ewa"), "x", "prepare the night medical shift", "en")
    assert out["kind"] == "plan_done" and fake.count("planner") == 2
    second = [c[2] for c in fake.calls if c[0] == "planner"][1]
    assert "Objections to fix" in second and "Marta is at 125 %" in second
    assert duty(conn, ids["marta"]) == "on"                                   # Marta was never moved


def test_two_rounds_then_the_supervisor_decides(env):
    conn, ids, fake, person = env
    fake.handlers["planner"] = lambda s, u: {"steps": NIGHT}
    fake.handlers["verifier"] = lambda s, u: {"verdicts": [{"step": 1, "verdict": "remove", "reason": "not needed"}],
                                              "missing": ["inform the shelter manager"]}
    out = planner.plan(conn, person("ewa"), "x", "prepare the night medical shift", "en")
    assert out["kind"] == "plan_queued" and fake.count("verifier") == 2 and fake.count("planner") == 3
    a = json.loads(conn.execute("SELECT args FROM approvals WHERE id = ?", (out["approval_id"],)).fetchone()[0])
    assert any("missing: inform" in o for o in a["objections"])


def test_plan_with_a_big_change_always_waits(env):
    conn, ids, fake, person = env
    fake.handlers["planner"] = lambda s, u: {"steps": [{"recipe": "close_incident", "args": {"incident_id": "Nysa"},
                                                        "why": "the flood is over"}]}
    fake.handlers["verifier"] = lambda s, u: {"verdicts": [], "missing": []}
    out = planner.plan(conn, person("ewa"), "x", "wrap up the Nysa flood", "en")
    assert out["kind"] == "plan_queued" and any("big change" in l for l in out["lines"])
    assert conn.execute("SELECT status FROM incidents WHERE id = ?", (ids["incident"],)).fetchone()[0] == "active"


def test_no_verifier_means_not_verified_and_waiting(env, monkeypatch):
    conn, ids, fake, person = env
    monkeypatch.setattr(llm, "available", lambda role: role == "main")
    fake.handlers["planner"] = lambda s, u: {"steps": NIGHT}
    out = planner.plan(conn, person("ewa"), "x", "prepare the night medical shift", "en")
    assert out["kind"] == "plan_queued" and any("Not verified" in l for l in out["lines"])


def test_loose_item_and_place_names_find_the_records(env):
    conn, ids, fake, person = env
    fake.handlers["router"] = route(kind="goal", recipe="transfer_stock",
                                    args={"item": "wody", "qty": 300, "from_place": "Magazyn A", "to_place": "szkoły"})
    out = router.handle(conn, person("ewa"), "przenieś 300 wody z Magazynu A do szkoły", "en")
    assert out["kind"] == "done", out
    assert out["args"]["item"] == "woda 1.5 l" and out["args"]["to_place"] == "Szkoła Podstawowa nr 2 Nysa"


def test_the_model_cannot_force_through_its_arguments(env):
    conn, ids, fake, person = env
    fake.handlers["router"] = route(kind="goal", recipe="delete_incident", args={"incident_id": "Nysa", "force": True})
    assert router.handle(conn, person("ewa"), "usuń projekt", "en")["kind"] == "confirm"
    fake.handlers["planner"] = lambda s, u: {"steps": [{"recipe": "close_incident",
                                                        "args": {"incident_id": "Nysa", "force": True}, "why": "-"}]}
    fake.handlers["verifier"] = lambda s, u: {"verdicts": [], "missing": []}
    out = planner.plan(conn, person("ewa"), "x", "wrap up", "en")
    assert out["kind"] == "plan_queued" and "force" not in out["steps"][0]["args"]


# ---------------------------------------------------------------- guards against invented facts (6 Dec, seen live)
def test_greeting_is_answered_by_code_and_never_becomes_a_report(env):
    conn, ids, fake, person = env
    for text in ("Hello", "Cześć!", "dzień dobry", "Dzięki", "ok"):
        out = router.handle(conn, person("anna"), text, "pl")
        assert out["kind"] == "unclear" and "Cześć" in out["lines"][0], text
    assert fake.calls == []                                            # the model was not asked at all
    assert conn.execute("SELECT COUNT(*) FROM incident_notes").fetchone()[0] == 0


def test_too_short_to_be_a_report(env):
    conn, ids, fake, person = env
    fake.handlers["router"] = lambda s, u: {"lang": "pl", "english": u, "kind": "volunteer_report"}
    fake.handlers["report"] = lambda s, u: {"summary": "30 families were displaced", "importance": "urgent"}
    out = router.handle(conn, person("anna"), "hel", "pl")
    assert out["kind"] == "unclear" and fake.count("report") == 0
    assert conn.execute("SELECT COUNT(*) FROM incident_notes").fetchone()[0] == 0


def test_report_summary_with_invented_numbers_is_not_used(env):
    conn, ids, fake, person = env
    fake.handlers["report"] = lambda s, u: {"summary": "In Nysa 30 families were displaced and 15 people are hurt.",
                                            "importance": "urgent", "suggested_action": "Send 15 medics."}
    text = "w szkole jest dużo ludzi i robi się ciasno"
    out = router.report(conn, person("anna"), ids["incident"], text)
    assert out["summary"] == text and out["importance"] == "info"     # the original words, no invented numbers
    assert conn.execute("SELECT COUNT(*) FROM alerts WHERE text LIKE '%30 families%'").fetchone()[0] == 0
    fake.handlers["report"] = lambda s, u: {"summary": "The kitchen served 120 meals.", "importance": "info"}
    assert router.report(conn, person("anna"), ids["incident"], "kuchnia wydała 120 posiłków")["summary"] == \
        "The kitchen served 120 meals."                                 # numbers from the text are fine


def test_yes_and_no_still_reach_the_model(env):
    conn, ids, fake, person = env
    fake.handlers["router"] = lambda s, u: {"lang": "pl", "english": u, "kind": "unclear", "reply": "?"}
    for text in ("tak", "nie"):
        router.handle(conn, person("ewa"), text, "pl")
    assert fake.count("router") == 2
