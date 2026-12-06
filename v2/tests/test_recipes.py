"""Step 4: recipes, one test per branch of docs/TREE.md section 3 (seed: v2/seed.py, clock fixed at NOW)."""
import random
from datetime import datetime

import pytest

from v2 import clock, db, recipes, seed
from v2.recipes import BigChange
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


def duty(conn, pid):
    return conn.execute("SELECT duty FROM people WHERE id = ?", (pid,)).fetchone()[0]


def on_task(conn, task_id):
    return {r[0] for r in conn.execute("SELECT person_id FROM assignments WHERE task_id = ? AND ended_at IS NULL",
                                       (task_id,))}


def task_status(conn, task_id):
    return conn.execute("SELECT status FROM tasks WHERE id = ?", (task_id,)).fetchone()[0]


# ---------------------------------------------------------------- release (3.1)
def test_release_unassigns_rests_and_replaces(env):
    conn, ids, sup, _ = env
    out = recipes.release(conn, sup, [ids["marta"]])
    assert duty(conn, ids["marta"]) == "resting"
    assert on_task(conn, ids["task_medical"]) == {ids["anna"], ids["iryna"]}   # Iryna: first aid 2, 0 h worked
    assert "Iryna Bondarenko took over Punkt medyczny w szkole" in out["done"]
    assert verify_log(conn)["ok"]


def test_release_without_replacement_still_releases_and_warns(env):
    conn, ids, sup, _ = env
    out = recipes.release(conn, sup, [ids["zofia"]])        # only cook left is Katarzyna, who is resting
    assert duty(conn, ids["zofia"]) == "resting"
    assert task_status(conn, ids["task_kitchen"]) == "unattended"
    assert any("Nobody is available" in w for w in out["warnings"])
    assert any("1 x cooking" in s for s in out["suggestions"])
    assert conn.execute("SELECT COUNT(*) FROM alerts WHERE key = ?", (f"unattended:{ids['task_kitchen']}",)).fetchone()[0]


def test_releasing_most_of_an_incident_is_a_big_change(env):
    conn, ids, sup, _ = env
    four = [ids["marta"], ids["anna"], ids["piotr"], ids["zofia"]]    # 4 of the 5 working = 80 % > 70 %
    with pytest.raises(BigChange, match="4 of 5"):
        recipes.release(conn, sup, four)
    assert duty(conn, ids["marta"]) == "on"                          # nothing changed
    out = recipes.release(conn, sup, four, force=True)
    assert all(duty(conn, p) == "resting" for p in four) and out["warnings"]


def test_volunteer_can_end_only_their_own_shift(env):
    conn, ids, _, person = env
    with pytest.raises(ToolError, match="only their own"):
        recipes.release(conn, person("anna"), [ids["marta"]])
    recipes.release(conn, person("anna"), [ids["anna"]])
    assert duty(conn, ids["anna"]) == "resting"


# ---------------------------------------------------------------- assign (3.3)
def test_assigning_without_the_skill_is_a_big_change(env):
    conn, ids, sup, _ = env
    with pytest.raises(BigChange, match="no skill 'first aid'"):
        recipes.assign_to_task(conn, sup, ids["jan"], ids["task_medical"])
    out = recipes.assign_to_task(conn, sup, ids["jan"], ids["task_medical"], force=True)
    assert ids["jan"] in on_task(conn, ids["task_medical"]) and duty(conn, ids["jan"]) == "on"
    assert out["warnings"] and out["suggestions"]


def test_assigning_someone_with_12_hours_is_a_big_change(env):
    conn, ids, sup, _ = env
    recipes.release(conn, sup, [ids["marta"]], replace=False)
    clock.set_now(datetime(2026, 12, 6, 14, 30))      # Marta's rest is over
    conn.execute("UPDATE duty_log SET started = '2026-12-06T00:00:00' WHERE person_id = ?", (ids["marta"],))
    with pytest.raises(BigChange, match="12 h"):      # now 12 h in the last 24 h
        recipes.assign_to_task(conn, sup, ids["marta"], ids["task_medical"])


def test_assign_moves_a_person_from_their_current_task(env):
    conn, ids, sup, _ = env
    out = recipes.assign_to_task(conn, sup, ids["michał"], ids["task_sorting"])   # already there: no change
    assert out["warnings"] == ["Michał Dąbrowski is already on Sortowanie darów."] and not out["done"]
    recipes.assign_to_task(conn, sup, ids["michał"], ids["task_transport"], force=True)   # moves him
    assert on_task(conn, ids["task_sorting"]) == set() and ids["michał"] in on_task(conn, ids["task_transport"])


# ---------------------------------------------------------------- replace (3.2)
def test_replace_picks_the_least_worked_qualified_person(env):
    conn, ids, sup, _ = env
    out = recipes.replace(conn, sup, ids["piotr"])
    assert on_task(conn, ids["task_transport"]) == {ids["jan"]}     # driver 2, 0 h in 24 h (beats Krzysztof, 1)
    assert duty(conn, ids["piotr"]) == "resting"
    assert "Jan Krawczyk replaced Piotr Kamiński on Transport wody z Magazynu B" in out["done"]


def test_replace_with_nobody_eligible_releases_anyway(env):
    conn, ids, sup, _ = env
    out = recipes.replace(conn, sup, ids["zofia"])
    assert duty(conn, ids["zofia"]) == "resting" and task_status(conn, ids["task_kitchen"]) == "unattended"
    assert out["warnings"] and out["suggestions"]


def test_replace_with_a_named_unqualified_person_needs_force(env):
    conn, ids, sup, _ = env
    with pytest.raises(BigChange):
        recipes.replace(conn, sup, ids["zofia"], person_in=ids["agnieszka"])
    assert ids["zofia"] in on_task(conn, ids["task_kitchen"])        # rolled back
    recipes.replace(conn, sup, ids["zofia"], person_in=ids["agnieszka"], force=True)
    assert on_task(conn, ids["task_kitchen"]) == {ids["agnieszka"]}


# ---------------------------------------------------------------- onboarding, incidents, tasks
def test_onboard_with_minimum_data(env):
    conn, ids, sup, _ = env
    out = recipes.onboard_volunteer(conn, sup, "Ola Nowicka", incident_id=ids["incident"])
    assert out["person_id"] and "phone" in out["suggestions"][0]


def test_open_incident_suggests_its_preset(env):
    conn, ids, sup, _ = env
    out = recipes.open_incident(conn, sup, "Pożar hali Brzeg", "fire", "Brzeg",
                                first_tasks=[{"title": "Ewakuacja hali", "type": "job", "estimate_h": 2}],
                                volunteers_needed=6)
    assert "'fire'" in out["suggestions"][0] and len(out["done"]) == 3


def test_lead_volunteer_completes_task(env):
    conn, ids, _, person = env
    recipes.complete_task(conn, person("michał"), ids["task_sorting"])
    assert task_status(conn, ids["task_sorting"]) == "done" and duty(conn, ids["michał"]) == "resting"
    with pytest.raises(ToolError, match="lead"):
        recipes.complete_task(conn, person("zofia"), ids["task_medical"])


def test_close_incident_needs_force_and_releases_everyone(env):
    conn, ids, sup, _ = env
    with pytest.raises(BigChange):
        recipes.close_incident(conn, sup, ids["incident"])
    recipes.close_incident(conn, sup, ids["incident"], force=True)
    assert conn.execute("SELECT COUNT(*) FROM assignments WHERE ended_at IS NULL").fetchone()[0] == 0
    assert conn.execute("SELECT status FROM incidents WHERE id = ?", (ids["incident"],)).fetchone()[0] == "closed"
    assert conn.execute("SELECT COUNT(*) FROM tasks WHERE status != 'done'").fetchone()[0] == 0


def test_delete_incident_suggests_close_then_deletes_with_force(env):
    conn, ids, sup, _ = env
    with pytest.raises(BigChange, match="Close it instead"):
        recipes.delete_incident(conn, sup, ids["incident"])
    recipes.delete_incident(conn, sup, ids["incident"], force=True)
    assert conn.execute("SELECT COUNT(*) FROM incidents WHERE id = ?", (ids["incident"],)).fetchone()[0] == 0
    assert verify_log(conn)["ok"]


# ---------------------------------------------------------------- supplies and victims
def test_stock_alert_raised_and_cleared(env):
    conn, ids, sup, _ = env
    out = recipes.change_stock(conn, sup, "woda", -20, "Szkoła Podstawowa", incident_id=ids["incident"])
    assert out["warnings"]                                                     # 100 < 200
    recipes.transfer_stock(conn, sup, "woda", 300, "Magazyn A", "Szkoła Podstawowa", ids["incident"])
    assert conn.execute("SELECT COUNT(*) FROM alerts WHERE key LIKE 'stock:%' AND closed_at IS NULL").fetchone()[0] == 0


def test_new_place_is_created_with_a_warning(env):
    conn, ids, sup, _ = env
    out = recipes.change_stock(conn, sup, "koc", 40, "Hala sportowa Nysa", incident_id=ids["incident"])
    assert any("New place" in w for w in out["warnings"])


def test_transfer_needs_enough_stock(env):
    conn, ids, sup, _ = env
    with pytest.raises(ToolError, match="has only"):
        recipes.transfer_stock(conn, sup, "apteczka", 100, "Magazyn A", "Szkoła Podstawowa")


def test_missing_people_alert(env):
    conn, ids, sup, _ = env
    out = recipes.update_victims(conn, sup, ids["incident"], "missing", count=2)
    assert out["totals"]["missing"] == 3 and out["warnings"]
    recipes.update_victims(conn, sup, ids["incident"], "found", name="Bartosz Pawlak")
    assert conn.execute("SELECT COUNT(*) FROM alerts WHERE key = ? AND closed_at IS NULL",
                        (f"missing:{ids['incident']}",)).fetchone()[0] == 1          # 2 still missing


# ---------------------------------------------------------------- crisis rotation (7.2)
def test_crisis_keeps_the_least_worked_share(env):
    conn, ids, *_ = env
    task = dict(conn.execute("SELECT * FROM tasks WHERE id = ?", (ids["task_medical"],)).fetchone())
    on = [{"person_id": ids["marta"]}, {"person_id": ids["anna"]}]
    assert recipes.crisis_keep(conn, task, on, random.Random(1)) == [ids["anna"]]   # ceil(0.3 x 2) = 1, Anna 3 h
