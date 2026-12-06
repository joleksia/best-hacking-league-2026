"""The showcase layer (make reset): three active incidents at once, every page and report still works."""
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from v2 import autopilot, clock, db, reports, rules, seed
from v2.ai import llm
from v2.web.app import create_app

NOW = datetime(2026, 12, 6, 12, 0, 0)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "available", lambda role: False)
    clock.set_now(NOW)
    path = tmp_path / "show.db"
    conn = db.connect(path)
    ids = seed.seed(conn, NOW, showcase=True)
    yield TestClient(create_app(path, run_autopilot=False)), conn, ids
    clock.set_now(None)


def test_three_active_incidents_with_their_own_people(env):
    _, conn, ids = env
    active = [r[0] for r in conn.execute("SELECT name FROM incidents WHERE status = 'active' ORDER BY id")]
    assert active == ["Powódź Nysa", "Pożar hali magazynowej, Kędzierzyn-Koźle", "Wykolejenie pociągu pod Brzegiem"]
    assert conn.execute("SELECT COUNT(*) FROM people").fetchone()[0] == len(seed.PEOPLE) + len(seed.SHOWCASE_PEOPLE)
    status = dict(conn.execute("SELECT title, status FROM tasks WHERE incident_id IN (?, ?)",
                               (ids["incident_fire"], ids["incident_train"])).fetchall())
    assert status["Ewakuacja mieszkańców ul. Portowej"] == "staffed"
    assert status["Punkt noclegowy w hali sportowej"] == "open"           # waits for people
    assert status["Informacja telefoniczna dla rodzin"] == "open"
    assert 80 <= rules.fatigue(conn, ids["łukasz"])["pct"] < 100           # a fatigue warning to show


def test_autopilot_acts_on_the_showcase(env):
    _, conn, ids = env
    steps = " | ".join(autopilot.run_cycle(conn))
    assert "Łukasz Grabowski" in steps and "Transport pasażerów do Wrocławia" in steps


def test_every_page_and_report_works_with_three_projects(env):
    client, conn, ids = env
    client.post("/login", data={"person_id": ids["ewa"], "pin": "1234"})
    for url in ["/", "/projects", "/people", "/supplies", "/approvals", "/settings", "/log", "/assistant"] + \
            [f"/projects/{ids[k]}" for k in ("incident", "incident_fire", "incident_train")]:
        r = client.get(url)
        assert r.status_code == 200 and "Traceback" not in r.text, url
    assert "Kędzierzyn-Koźle" in client.get("/").text and "Brzeg" in client.get("/projects").text
    for key in ("incident_fire", "incident_train"):
        d, summ = reports.build(conn, ids[key], "pl")
        assert summ["sentences"] and reports.pdf(d, summ, "pl")[:5] == b"%PDF-"
    client.post("/login", data={"person_id": ids["olena"], "pin": "1234"})       # a showcase volunteer can log in
    assert "Punkt pomocy pasażerom na dworcu" in client.get("/me").text


def test_make_reset_loads_the_showcase(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    seed.main()
    assert "3 active projects" in capsys.readouterr().out
    monkeypatch.setenv("LACZNIK_V2_SHOWCASE", "0")
    seed.main()
    assert "1 active projects" in capsys.readouterr().out
