"""Step 5: one test per branch of the autopilot cycle (docs/TREE.md 4 and 7.2) and the approvals queue."""
import random
from datetime import datetime, timedelta

import pytest

from v2 import approvals, autopilot, clock, db, seed
from v2.tools import ToolError, verify_log

NOW = datetime(2026, 12, 6, 12, 0, 0)


@pytest.fixture
def env(tmp_path):
    clock.set_now(NOW)
    conn = db.connect(tmp_path / "t.db")
    ids = seed.seed(conn, NOW)
    person = lambda key: dict(conn.execute("SELECT * FROM people WHERE id = ?", (ids[key],)).fetchone())
    yield conn, ids, person("ewa"), person
    clock.set_now(None)


def cycle(conn, seed_=1):
    return autopilot.run_cycle(conn, random.Random(seed_))


def later(minutes):
    clock.set_now(clock.now() + timedelta(minutes=minutes))


def on_task(conn, task_id):
    return {r[0] for r in conn.execute("SELECT person_id FROM assignments WHERE task_id = ? AND ended_at IS NULL",
                                       (task_id,))}


def duty(conn, pid):
    return conn.execute("SELECT duty FROM people WHERE id = ?", (pid,)).fetchone()[0]


def task(conn, tid):
    return dict(conn.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone())


def open_alert(conn, key):
    return conn.execute("SELECT COUNT(*) FROM alerts WHERE key = ? AND closed_at IS NULL", (key,)).fetchone()[0]


def set_mode(conn, mode):
    db.set_rule(conn, "autonomy", mode)


def worked(conn, pid, hours):
    """Make a person's current shift (and assignment) start `hours` ago."""
    start = clock.iso(clock.now() - timedelta(hours=hours))
    conn.execute("UPDATE duty_log SET started = ? WHERE person_id = ? AND ended IS NULL", (start, pid))
    conn.execute("UPDATE assignments SET assigned_at = ? WHERE person_id = ? AND ended_at IS NULL", (start, pid))


def rest_everyone_free(conn, ids):
    conn.execute("UPDATE people SET duty = 'resting', resting_until = ? WHERE duty = 'off'",
                 (clock.iso(NOW + timedelta(days=1)),))


# ---------------------------------------------------------------- fatigue
def test_first_cycle_replaces_the_exhausted_medic(env):
    conn, ids, *_ = env
    report = cycle(conn)                                       # Marta: 10 h non-stop = 125 %
    assert "replaced Marta Nowak on Punkt medyczny w szkole" in report
    assert on_task(conn, ids["task_medical"]) == {ids["anna"], ids["iryna"]}
    assert duty(conn, ids["marta"]) == "resting" and verify_log(conn)["ok"]


def test_warning_at_80_percent_is_raised_once(env):
    conn, ids, *_ = env
    worked(conn, ids["piotr"], 6.5)                            # 6.5 / 8 = 81 %
    assert any("warned about Piotr" in r for r in cycle(conn))
    assert open_alert(conn, f"warn:{ids['piotr']}") == 1
    assert not any("warned about Piotr" in r for r in cycle(conn))


def test_release_when_nobody_can_replace_but_the_task_keeps_its_share(env):
    conn, ids, *_ = env
    rest_everyone_free(conn, ids)                              # no medic free; Anna (3 h) stays on the task
    report = cycle(conn)
    assert "released Marta Nowak (125 %)" in report
    assert on_task(conn, ids["task_medical"]) == {ids["anna"]} and duty(conn, ids["marta"]) == "resting"


def test_crisis_rotation_keeps_the_last_cook_and_swaps_after_2_hours(env):
    conn, ids, *_ = env
    worked(conn, ids["zofia"], 9)                              # 112 %, Katarzyna resting: nobody to replace
    report = cycle(conn)
    assert any("crisis rotation on Kuchnia polowa: keeping Zofia" in r for r in report)
    assert on_task(conn, ids["task_kitchen"]) == {ids["zofia"]} and open_alert(conn, f"crisis:{ids['task_kitchen']}")
    assert not any("crisis rotation on Kuchnia" in r for r in cycle(conn))     # the alert is not repeated
    later(6 * 60 + 5)                                          # Katarzyna's rest is over; she is over the limit too
    report = cycle(conn)
    assert "crisis rotation: Katarzyna Wiśniewska took over from Zofia Mazur" in report
    assert on_task(conn, ids["task_kitchen"]) == {ids["katarzyna"]}


def test_manual_mode_queues_instead_of_acting_and_never_twice(env):
    conn, ids, sup, _ = env
    set_mode(conn, "manual")
    report = cycle(conn)
    assert "waiting for approval: replaced Marta Nowak on Punkt medyczny w szkole" in report
    assert ids["marta"] in on_task(conn, ids["task_medical"])
    cycle(conn)
    queued = [a for a in approvals.pending(conn) if a["recipe"] == "replace"]
    assert len(queued) == 1
    out = approvals.decide(conn, sup, queued[0]["id"], True)
    assert out["status"] == "approved" and ids["marta"] not in on_task(conn, ids["task_medical"])
    with pytest.raises(ToolError, match="already decided"):
        approvals.decide(conn, sup, queued[0]["id"], True)


def test_assisted_mode_runs_medium_risk(env):
    conn, ids, *_ = env
    set_mode(conn, "assisted")
    assert "replaced Marta Nowak on Punkt medyczny w szkole" in cycle(conn)


def test_rejecting_keeps_things_as_they_are(env):
    conn, ids, sup, person = env
    set_mode(conn, "manual")
    cycle(conn)
    a = next(a for a in approvals.pending(conn) if a["recipe"] == "replace")
    with pytest.raises(ToolError):
        approvals.decide(conn, person("anna"), a["id"], True)     # volunteers cannot decide
    assert approvals.decide(conn, sup, a["id"], False)["status"] == "rejected"
    assert ids["marta"] in on_task(conn, ids["task_medical"])


# ---------------------------------------------------------------- rotation
def test_rotation_hands_over_before_the_stint_ends(env):
    conn, ids, *_ = env
    conn.execute("UPDATE assignments SET assigned_at = ? WHERE person_id = ?",
                 (clock.iso(NOW - timedelta(hours=7.2)), ids["anna"]))   # stint 7.2 h, fatigue still 3 h
    report = cycle(conn)
    assert "rotation on Punkt medyczny w szkole: Anna Lewandowska handed over" in report
    assert ids["anna"] not in on_task(conn, ids["task_medical"])


def test_no_rotation_without_a_qualified_replacement(env):
    conn, ids, *_ = env
    conn.execute("UPDATE assignments SET assigned_at = ? WHERE person_id = ?",
                 (clock.iso(NOW - timedelta(hours=7.2)), ids["zofia"]))
    assert not any("rotation on Kuchnia" in r for r in cycle(conn))   # shift mode: Zofia stays
    assert ids["zofia"] in on_task(conn, ids["task_kitchen"])


# ---------------------------------------------------------------- task time frames
def check_card(conn, tid):
    return next(a for a in approvals.pending(conn) if a["kind"] == "task_check" and a["task_id"] == tid)


def test_job_check_card_then_overdue(env):
    conn, ids, *_ = env
    assert "asked whether Transport wody z Magazynu B is finished" in cycle(conn)
    assert check_card(conn, ids["task_transport"])
    later(20)
    assert not any("overdue" in r for r in cycle(conn))         # still within the 30 min grace
    later(15)
    assert "Transport wody z Magazynu B is overdue" in cycle(conn)
    assert task(conn, ids["task_transport"])["status"] == "overdue"
    assert open_alert(conn, f"overdue:{ids['task_transport']}")
    assert not any("overdue" in r for r in cycle(conn))         # only once


def test_answering_finished_completes_the_job(env):
    conn, ids, sup, _ = env
    cycle(conn)
    approvals.decide(conn, sup, check_card(conn, ids["task_transport"])["id"], True, {"finished": True})
    assert task(conn, ids["task_transport"])["status"] == "done" and duty(conn, ids["piotr"]) == "resting"


def test_a_check_card_without_an_answer_stays_open(env):
    conn, ids, sup, _ = env
    cycle(conn)
    card = check_card(conn, ids["task_transport"])
    with pytest.raises(ToolError, match="finished, or the hours"):
        approvals.decide(conn, sup, card["id"], True, {})
    assert check_card(conn, ids["task_transport"])["id"] == card["id"]


def test_answering_extend(env):
    conn, ids, sup, _ = env
    cycle(conn)
    out = approvals.decide(conn, sup, check_card(conn, ids["task_transport"])["id"], True, {"extend_h": 2})
    t = task(conn, ids["task_transport"])
    assert out["status"] == "approved" and t["expected_end"] == "2026-12-06T14:00:00" and t["checked_at"] is None
    later(121)
    assert "asked whether Transport wody z Magazynu B is finished" in cycle(conn)


def test_ongoing_task_extends_itself_without_an_answer(env):
    conn, ids, *_ = env
    conn.execute("UPDATE tasks SET expected_end = ? WHERE id = ?", (clock.iso(NOW), ids["task_kitchen"]))
    assert "asked whether Kuchnia polowa is finished" in cycle(conn)
    later(31)
    assert "Kuchnia polowa auto-extended by 6 h" in cycle(conn)
    t = task(conn, ids["task_kitchen"])
    assert t["extensions"] == 1 and t["checked_at"] is None
    assert not [a for a in approvals.pending(conn) if a["task_id"] == ids["task_kitchen"]]   # card expired
    later(6 * 60)
    assert "asked whether Kuchnia polowa is finished" in cycle(conn)                       # asks again


def test_ongoing_task_waits_for_an_answer_in_manual_mode(env):
    conn, ids, *_ = env
    set_mode(conn, "manual")
    conn.execute("UPDATE tasks SET expected_end = ? WHERE id = ?", (clock.iso(NOW), ids["task_kitchen"]))
    cycle(conn)
    later(31)
    assert not any("auto-extended" in r for r in cycle(conn))
    assert task(conn, ids["task_kitchen"])["extensions"] == 0


def test_taper_task_winds_down_one_person_at_a_time(env):
    conn, ids, sup, _ = env
    from v2 import recipes
    recipes.assign_to_task(conn, sup, ids["paweł"], ids["task_sorting"])
    conn.execute("UPDATE tasks SET expected_end = ? WHERE id = ?", (clock.iso(NOW), ids["task_sorting"]))
    cycle(conn)
    later(31)
    report = cycle(conn)
    assert "wind-down of Sortowanie darów: released Michał Dąbrowski" in report     # 1 h beats Paweł's 0 h
    assert on_task(conn, ids["task_sorting"]) == {ids["paweł"]}
    later(10)
    assert not any("Sortowanie" in r for r in cycle(conn))                          # next step in 30 min
    later(21)
    assert "wind-down of Sortowanie darów: released Paweł Zając" in cycle(conn)
    later(31)
    assert "Sortowanie darów wound down and closed (not confirmed)" in cycle(conn)
    assert task(conn, ids["task_sorting"])["status"] == "done"


# ---------------------------------------------------------------- exhausted, completion, log
def test_staff_exhausted_alert_opens_and_closes(env):
    conn, ids, sup, _ = env
    set_mode(conn, "manual")                                   # nothing gets released
    rest_everyone_free(conn, ids)
    worked(conn, ids["piotr"], 7)                              # Marta 125 %, Piotr 87 %: 2 of 5 = 40 %
    db.set_rule(conn, "exhausted_share", "0.4")
    assert any("staff exhausted in Powódź Nysa" in r for r in cycle(conn))
    assert open_alert(conn, f"exhausted:{ids['incident']}")
    conn.execute("UPDATE people SET duty = 'off', resting_until = NULL WHERE id = ?", (ids["jan"],))
    cycle(conn)                                                # Jan is free again for transport
    assert not open_alert(conn, f"exhausted:{ids['incident']}")


def test_missing_information_is_grouped_every_12_hours(env):
    conn, ids, *_ = env
    report = cycle(conn)
    assert any("grouped 2 records with missing information" in r for r in report)
    assert not any("grouped" in r for r in cycle(conn))
    later(12 * 60)
    assert any("grouped" in r for r in cycle(conn))
    completion = conn.execute("SELECT status, COUNT(*) FROM approvals WHERE kind = 'completion' GROUP BY status")
    assert dict(completion.fetchall()) == {"expired": 1, "pending": 1}


def test_cycle_is_logged_and_the_chain_holds(env):
    conn, *_ = env
    cycle(conn)
    assert conn.execute("SELECT value FROM settings WHERE key = 'state:autopilot_last'").fetchone()[0] == clock.iso(NOW)
    assert conn.execute("SELECT COUNT(*) FROM log WHERE kind = 'autopilot'").fetchone()[0] == 1
    assert verify_log(conn)["ok"]
