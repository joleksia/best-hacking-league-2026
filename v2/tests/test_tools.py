"""Step 3: atomic tools. One test per precondition that protects the dependency order in docs/TREE.md."""
from datetime import datetime, timedelta

import pytest

from v2 import clock, db, rules, seed
from v2.tools import REGISTRY, ToolError, verify_log
from v2.tools import incidents, info, people, supplies, tasks

NOW = datetime(2026, 12, 6, 12, 0, 0)


@pytest.fixture
def env(tmp_path):
    clock.set_now(NOW)
    conn = db.connect(tmp_path / "t.db")
    ids = seed.seed(conn, NOW)
    sup = dict(conn.execute("SELECT * FROM people WHERE id = ?", (ids["ewa"],)).fetchone())
    vol = dict(conn.execute("SELECT * FROM people WHERE id = ?", (ids["ołeh"],)).fetchone())
    yield conn, ids, sup, vol
    clock.set_now(None)


def run(conn, fn, *a, **kw):
    with db.tx(conn):
        return fn(conn, *a, **kw)


# ---------------------------------------------------------------- registry and docs
def test_every_tool_is_documented_in_the_same_shape():
    assert len(REGISTRY) >= 20
    for name, info_ in REGISTRY.items():
        for part in ("Recipe:", "Needs:", "Does:", "Logs:"):
            assert part in info_.doc, f"{name} docstring lacks {part}"


# ---------------------------------------------------------------- people and duty
def test_off_duty_needs_unassign_first(env):
    conn, ids, sup, _ = env
    with pytest.raises(ToolError, match="Unassign first"):
        run(conn, people.person_set_duty, sup, ids["marta"], "off")
    run(conn, tasks.unassign, sup, ids["task_medical"], ids["marta"])
    out = run(conn, people.person_set_duty, sup, ids["marta"], "resting")
    p = conn.execute("SELECT duty, resting_until FROM people WHERE id = ?", (ids["marta"],)).fetchone()
    assert out["changed"] and p["duty"] == "resting" and p["resting_until"] == "2026-12-06T13:00:00"  # 1 h rest


def test_resting_person_needs_force_to_come_back(env):
    conn, ids, sup, _ = env
    with pytest.raises(ToolError, match="resting until"):
        run(conn, people.person_set_duty, sup, ids["katarzyna"], "on")
    out = run(conn, people.person_set_duty, sup, ids["katarzyna"], "on", force=True)
    assert out["warnings"]


def test_volunteer_changes_only_themself(env):
    conn, ids, _, vol = env
    with pytest.raises(ToolError, match="only their own"):
        run(conn, people.person_set_duty, vol, ids["marta"], "on")
    assert run(conn, people.person_set_duty, vol, vol["id"], "on")["changed"]


def test_onboarding_with_minimum_data_fills_the_completion_list(env):
    conn, ids, sup, _ = env
    out = run(conn, people.person_create, sup, "Nowa Osoba", incident_id=ids["incident"])
    assert "phone" in out["missing"] and "blood type" in out["missing"]
    run(conn, people.person_set_skills, sup, out["person_id"], {"driver": 2}, ["pl"])
    open_fields = {r[0] for r in conn.execute("SELECT field FROM missing_info WHERE subject = ? AND filled_at IS NULL",
                                              (f"person:{out['person_id']}",))}
    assert "skills" not in open_fields and "languages" not in open_fields and "phone" in open_fields


def test_find_people_ignores_polish_letters(env):
    conn, ids, sup, _ = env
    assert [p["id"] for p in people.find_people(conn, sup, "olech")] == [] and \
        [p["id"] for p in people.find_people(conn, sup, "oleh")] == [ids["ołeh"]]


# ---------------------------------------------------------------- fatigue
def test_fatigue_from_the_schedule(env):
    conn, ids, *_ = env
    marta = rules.fatigue(conn, ids["marta"])            # 10 h continuous, limit 8 h -> 125 %
    piotr = rules.fatigue(conn, ids["piotr"])            # 5 h -> 63 %
    assert marta["pct"] == 125 and marta["level"] == "release" and marta["reason"] == "continuous"
    assert piotr["pct"] == 62 or piotr["pct"] == 63
    assert rules.fatigue(conn, ids["jan"])["pct"] == 0   # worked 30-24 h ago, nothing in the last 24 h


def test_self_reported_tiredness_counts(env):
    conn, ids, sup, _ = env
    run(conn, people.person_report_tired, sup, ids["zofia"], 5)
    assert rules.fatigue(conn, ids["zofia"])["pct"] == 100


# ---------------------------------------------------------------- tasks and assignments
def test_assign_needs_on_duty_first(env):
    conn, ids, sup, _ = env
    with pytest.raises(ToolError, match="not on duty"):
        run(conn, tasks.assign, sup, ids["task_sorting"], ids["paweł"])
    run(conn, people.person_set_duty, sup, ids["paweł"], "on")
    run(conn, tasks.assign, sup, ids["task_sorting"], ids["paweł"])
    assert conn.execute("SELECT status FROM tasks WHERE id = ?", (ids["task_sorting"],)).fetchone()[0] == "staffed"


def test_assign_over_fatigue_needs_force_and_warns(env):
    conn, ids, sup, _ = env
    run(conn, tasks.unassign, sup, ids["task_medical"], ids["marta"])
    with pytest.raises(ToolError, match="fatigue would reach"):
        run(conn, tasks.assign, sup, ids["task_medical"], ids["marta"])
    out = run(conn, tasks.assign, sup, ids["task_medical"], ids["marta"], force=True)
    assert out["warnings"] and "fatigue" in out["warnings"][0]


def test_assign_checks_skill_and_one_task_at_a_time(env):
    conn, ids, sup, _ = env
    with pytest.raises(ToolError, match="already on"):
        run(conn, tasks.assign, sup, ids["task_sorting"], ids["piotr"])
    run(conn, people.person_set_duty, sup, ids["jan"], "on")
    with pytest.raises(ToolError, match="no skill 'logistics'"):
        run(conn, tasks.assign, sup, ids["task_sorting"], ids["jan"])


def test_done_needs_unassigned_task(env):
    conn, ids, sup, _ = env
    with pytest.raises(ToolError, match="complete_task"):
        run(conn, tasks.task_set_status, sup, ids["task_kitchen"], "done")


def test_extend_moves_end_and_clears_overdue(env):
    conn, ids, sup, _ = env
    run(conn, tasks.task_set_status, sup, ids["task_transport"], "overdue")
    out = run(conn, tasks.task_extend, None, ids["task_transport"], 2, confirmed=False)
    t = conn.execute("SELECT status, extensions FROM tasks WHERE id = ?", (ids["task_transport"],)).fetchone()
    assert out["expected_end"] == "2026-12-06T14:00:00" and t["status"] == "staffed" and t["extensions"] == 1


def test_task_create_with_estimate(env):
    conn, ids, sup, _ = env
    out = run(conn, tasks.task_create, sup, ids["incident"], "Worki z piaskiem", type="taper", estimate_h=3,
              headcount=4)
    assert out["expected_end"] == "2026-12-06T15:00:00"
    with pytest.raises(ToolError, match="type"):
        run(conn, tasks.task_create, sup, ids["incident"], "X", type="weird")


# ---------------------------------------------------------------- incidents
def test_close_and_delete_need_people_released_and_delete_needs_force(env):
    conn, ids, sup, _ = env
    with pytest.raises(ToolError, match="close_incident"):
        run(conn, incidents.incident_set_status, sup, ids["incident"], "closed")
    with pytest.raises(ToolError, match="Close it instead"):
        run(conn, incidents.incident_delete, sup, ids["incident"])
    with pytest.raises(ToolError, match="still working"):
        run(conn, incidents.incident_delete, sup, ids["incident"], force=True)


def test_volunteer_cannot_lead(env):
    conn, ids, sup, _ = env
    with pytest.raises(ToolError, match="volunteer"):
        run(conn, incidents.incident_add_member, sup, ids["incident"], ids["marta"], "lead")
    run(conn, incidents.incident_add_member, sup, ids["incident"], ids["tomasz"], "lead")
    roles = dict(conn.execute("SELECT person_id, role FROM incident_members WHERE incident_id = ? AND role != 'member'",
                              (ids["incident"],)).fetchall())
    assert roles == {ids["tomasz"]: "lead", ids["ewa"]: "supervisor"}


# ---------------------------------------------------------------- supplies and info
def test_stock_never_negative_and_unknown_items_are_created(env):
    conn, ids, sup, _ = env
    with pytest.raises(ToolError, match="has only 120"):
        run(conn, supplies.stock_adjust, sup, ids["water"], ids["shelter"], -500)
    item = run(conn, supplies.item_get_or_create, sup, "latarka", incident_id=ids["incident"])
    assert item["created"]
    out = run(conn, supplies.stock_adjust, sup, item["item_id"], ids["warehouse_a"], 30)
    assert out["qty"] == 30
    assert conn.execute("SELECT COUNT(*) FROM missing_info WHERE subject = ?", (f"item:{item['item_id']}",)).fetchone()[0]


def test_ambiguous_place_asks(env):
    conn, ids, sup, _ = env
    with pytest.raises(ToolError, match="matches several"):
        run(conn, supplies.place_get_or_create, sup, "magazyn")


def test_alerts_are_not_repeated(env):
    conn, ids, sup, _ = env
    a = run(conn, info.alert_raise, None, "warning", "Marta 80 %", ids["incident"], key="warn:marta")
    b = run(conn, info.alert_raise, None, "warning", "Marta 80 %", ids["incident"], key="warn:marta")
    assert a["alert_id"] and b["repeated"]


def test_victims_named_and_counted(env):
    conn, ids, sup, _ = env
    run(conn, info.victims_update, sup, ids["incident"], "injured", count=3)
    out = run(conn, info.victims_update, sup, ids["incident"], "found", name="Bartosz Pawlak")
    assert out["totals"]["injured"] == 4 and out["totals"].get("missing", 0) == 0 and out["totals"]["found"] == 1


def test_volunteer_note_only_in_own_incident(env):
    conn, ids, sup, vol = env
    out = run(conn, info.incident_note_add, vol, ids["incident"], "Brakuje koców w sali 2", "action")
    assert out["importance"] == "action"


# ---------------------------------------------------------------- log
def test_log_hash_chain_detects_edits(env):
    conn, ids, sup, _ = env
    run(conn, tasks.unassign, sup, ids["task_kitchen"], ids["zofia"])
    assert verify_log(conn)["ok"]
    conn.execute("UPDATE log SET text = 'nothing happened' WHERE id = 1")
    assert verify_log(conn) == {"ok": False, "first_bad_id": 1, "checked": 0}


def test_failed_tool_changes_nothing(env):
    conn, ids, sup, _ = env
    before = conn.execute("SELECT COUNT(*) FROM log").fetchone()[0]
    with pytest.raises(ToolError):
        with db.tx(conn):
            tasks.unassign(conn, sup, ids["task_kitchen"], ids["zofia"])
            tasks.unassign(conn, sup, ids["task_kitchen"], ids["zofia"])   # second time fails -> both roll back
    assert conn.execute("SELECT COUNT(*) FROM log").fetchone()[0] == before
    assert tasks.assigned(conn, ids["task_kitchen"])
