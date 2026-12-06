"""Step 2 checks: the schema loads, the seed gives every tree branch something to do."""
from datetime import datetime

import pytest

from v2 import db, seed

NOW = datetime(2026, 12, 6, 12, 0, 0)


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    seed.seed(c, NOW)
    return c


def one(conn, sql, *args):
    return conn.execute(sql, args).fetchone()[0]


def test_settings_have_defaults_and_can_change(conn):
    assert db.rule(conn, "max_hours_24h") == 12
    db.set_rule(conn, "max_hours_24h", "10")
    assert db.rule(conn, "max_hours_24h") == 10
    with pytest.raises(KeyError):
        db.set_rule(conn, "no_such_rule", "1")


def test_seed_counts(conn):
    assert one(conn, "SELECT COUNT(*) FROM people") == 15
    assert one(conn, "SELECT COUNT(*) FROM incidents WHERE status = 'active'") == 1
    assert one(conn, "SELECT COUNT(*) FROM people WHERE duty = 'on'") == 5
    assert one(conn, "SELECT COUNT(*) FROM assignments WHERE ended_at IS NULL") == 5


def test_seed_has_work_for_every_branch(conn):
    # a task past its expected end (task check card): transport started 5 h ago with a 4 h estimate
    assert one(conn, "SELECT COUNT(*) FROM tasks WHERE expected_end < ?", seed.iso(NOW)) == 1
    # a task without an estimate
    assert one(conn, "SELECT COUNT(*) FROM tasks WHERE expected_end IS NULL") == 1
    # one task of each type
    assert {r[0] for r in conn.execute("SELECT type FROM tasks")} == {"ongoing", "job", "taper"}
    assert db.rule(conn, "min_rest_h") == 1 and db.rule(conn, "assign_max") == 90
    # someone on duty for 10 h (over 100 % with the default 8 h continuous limit)
    assert one(conn, "SELECT COUNT(*) FROM duty_log WHERE ended IS NULL AND started <= ?",
               "2026-12-06T02:00:00") == 1
    # stock below minimum at the shelter (water 120 < 200)
    assert one(conn, "SELECT COUNT(*) FROM stock s JOIN items i ON i.id = s.item_id "
                     "JOIN places p ON p.id = s.place_id WHERE p.kind = 'shelter' AND s.qty < i.min_level") >= 1
    assert one(conn, "SELECT COUNT(*) FROM victims WHERE status = 'missing'") == 1


def test_stock_never_negative(conn):
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE stock SET qty = -1 WHERE place_id = ?", (1,))


def test_tx_rolls_back(conn):
    before = one(conn, "SELECT COUNT(*) FROM log")
    with pytest.raises(RuntimeError):
        with db.tx(conn):
            conn.execute("INSERT INTO log(kind, text, prev_hash, hash) VALUES ('x', 'y', '', '')")
            raise RuntimeError
    assert one(conn, "SELECT COUNT(*) FROM log") == before


def test_warsaw_psp_shelters_are_loaded_once(tmp_path):
    from v2 import db
    conn = db.connect(tmp_path / "s.db")
    n = conn.execute("SELECT COUNT(*) FROM shelters").fetchone()[0]
    assert n == 302 and conn.execute("SELECT COUNT(*) FROM shelters WHERE address NOT LIKE '%Warszawa%'").fetchone()[0] == 0
    conn.close()
    assert db.connect(tmp_path / "s.db").execute("SELECT COUNT(*) FROM shelters").fetchone()[0] == 302
