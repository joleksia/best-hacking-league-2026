"""Step 5: adjustable decision-tree variables and fatigue presets (docs/TREE.md 8, 10, 10a)."""
from datetime import datetime

import pytest

from v2 import clock, db, rules, seed, settings_tree as st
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


def value(conn, key):
    return conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()[0]


def test_change_is_range_checked_and_logged(env):
    conn, ids, sup, _ = env
    with db.tx(conn):
        out = st.set_values(conn, sup, {"max_continuous_h": "6"}, why="heat wave")
    assert out["changed"] == {"max_continuous_h": "6"} and value(conn, "max_continuous_h") == "6"
    entry = conn.execute("SELECT text FROM log ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert entry == "Settings changed: max_continuous_h 8 -> 6 (heat wave)" and verify_log(conn)["ok"]
    with pytest.raises(ToolError, match="between 1 and 16"):
        st.set_values(conn, sup, {"max_continuous_h": "30"})
    with pytest.raises(ToolError, match="not a number"):
        st.set_values(conn, sup, {"fatigue_warn": "lots"})
    with pytest.raises(ToolError, match="Unknown setting"):
        st.set_values(conn, sup, {"pin_hash": "x"})
    with pytest.raises(ToolError, match="choose one of"):
        st.set_values(conn, sup, {"autonomy": "yolo"})


def test_thresholds_must_keep_their_order(env):
    conn, _, sup, _ = env
    with pytest.raises(ToolError, match="warn <= no new assignment <= release"):
        st.set_values(conn, sup, {"fatigue_warn": "95"})            # 95 > assign_max 90
    with db.tx(conn):                                                # moving all three together is fine
        st.set_values(conn, sup, {"fatigue_warn": "95", "assign_max": "100", "fatigue_release": "110"})
    with pytest.raises(ToolError, match="non-stop"):
        st.set_values(conn, sup, {"max_hours_24h": "6"})            # below max_continuous_h 8


def test_new_values_change_fatigue_at_once(env):
    conn, ids, sup, _ = env
    before = rules.fatigue(conn, ids["piotr"])["pct"]                # 5 h of 8 h non-stop
    with db.tx(conn):
        st.set_values(conn, sup, {"max_continuous_h": "5"})
    assert before < 100 <= rules.fatigue(conn, ids["piotr"])["pct"]


def test_only_supervisors_change_settings(env):
    conn, _, _, person = env
    with pytest.raises(ToolError):
        st.set_values(conn, person("anna"), {"min_rest_h": "2"})


def test_fire_preset_applies_and_stays_editable(env):
    conn, _, sup, _ = env
    with db.tx(conn):
        out = st.apply_preset(conn, sup, "fire")
    assert out["changed"] == {"max_hours_24h": "10", "max_continuous_h": "4", "fatigue_warn": "75",
                              "assign_max": "85"}
    assert value(conn, "preset") == "fire"
    with db.tx(conn):
        st.set_values(conn, sup, {"max_continuous_h": "5"})         # edited after the preset
    fatigue = next(b for b in st.tree(conn) if b["id"] == "fatigue")
    cont = next(v for v in fatigue["vars"] if v["key"] == "max_continuous_h")
    assert cont["value"] == "5" and cont["preset_value"] == "4"     # the page shows both
    with pytest.raises(ToolError, match="No preset"):
        st.apply_preset(conn, sup, "volcano")


def test_every_preset_passes_its_own_checks(env):
    conn, _, sup, _ = env
    for name in st.PRESETS:
        with db.tx(conn):
            st.apply_preset(conn, sup, name)
    assert verify_log(conn)["ok"]


def test_saving_the_same_values_logs_nothing(env):
    conn, _, sup, _ = env
    n = conn.execute("SELECT COUNT(*) FROM log").fetchone()[0]
    with db.tx(conn):
        assert st.set_values(conn, sup, {"max_hours_24h": "12"})["changed"] == {}
    assert conn.execute("SELECT COUNT(*) FROM log").fetchone()[0] == n


def test_every_tree_variable_has_a_default(env):
    assert set(st.VARS) <= set(db.DEFAULT_SETTINGS)
