"""PSP refuge points for all of Poland: loading, upgrading an older database, the map API and the nearest points."""
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from v2 import clock, db, seed
from v2.web.app import create_app

POLAND = Path(db.__file__).with_name("shelters_poland.csv.gz")
needs_file = pytest.mark.skipif(not POLAND.exists(), reason="shelters_poland.csv.gz not present")


@needs_file
def test_all_of_poland_is_loaded_once_and_upgrades_a_warsaw_database(tmp_path, monkeypatch):
    path = tmp_path / "p.db"
    conn = db.connect(path)                                   # conftest: the Warsaw file
    assert conn.execute("SELECT COUNT(*) FROM shelters").fetchone()[0] == 302
    conn.close()
    monkeypatch.setattr(db, "SHELTERS", POLAND)
    conn = db.connect(path)                                   # an older database gets the missing points
    assert conn.execute("SELECT COUNT(*) FROM shelters").fetchone()[0] == 87806
    assert db.load_shelters(conn) == 0                        # once only
    n24 = conn.execute("SELECT COUNT(*) FROM shelters WHERE availability = 'Całodobowa'").fetchone()[0]
    assert n24 == 19579
    near = db.nearest_shelters(conn, 50.4747, 17.3344)        # Nysa, the demo flood
    assert len(near) == 3 and near[0]["km"] <= near[1]["km"] <= near[2]["km"] <= 1
    assert all(s["availability"] == "Całodobowa" and "Nysa" in s["address"] for s in near)


def test_km_and_nearest_without_points(tmp_path):
    assert db.km(52.2297, 21.0122, 50.0647, 19.9450) == pytest.approx(252, abs=3)     # Warsaw-Kraków
    conn = db.connect(tmp_path / "n.db")
    assert db.nearest_shelters(conn, 54.0, 14.0) == []         # Baltic Sea: nothing within 30 km


@pytest.fixture
def client(tmp_path):
    now = datetime(2026, 12, 6, 12, 0, 0)
    clock.set_now(now)
    path = tmp_path / "w.db"
    conn = db.connect(path)
    ids = seed.seed(conn, now)
    c = TestClient(create_app(path, run_autopilot=False))
    c.post("/login", data={"person_id": ids["ewa"], "pin": "1234"})
    yield c
    clock.set_now(None)


def test_map_api_clusters_when_zoomed_out_and_points_when_zoomed_in(client):
    d = client.get("/api/shelters").json()                     # no viewport: everything, clustered
    assert d["mode"] == "clusters" and d["total"] == 302 and sum(c["n"] for c in d["clusters"]) == 302
    assert d["open_24h"] == sum(c["n24"] for c in d["clusters"])
    d = client.get("/api/shelters", params={"bbox": "20.85,52.10,21.27,52.37", "zoom": 9}).json()
    assert d["mode"] == "clusters" and 1 <= len(d["clusters"]) < 302
    d = client.get("/api/shelters", params={"bbox": "20.95,52.20,21.05,52.26", "zoom": 14}).json()
    assert d["mode"] == "points" and d["total"] == len(d["points"]) > 0
    assert {"id", "lat", "lon", "address", "availability"} <= set(d["points"][0])
    assert all(52.20 <= p["lat"] <= 52.26 and 20.95 <= p["lon"] <= 21.05 for p in d["points"])
    assert client.get("/api/shelters", params={"bbox": "nonsense"}).status_code == 400


def test_dashboard_has_the_poland_layer(client):
    page = client.get("/").text
    assert "Punkty schronienia PSP (ca\\u0142a Polska)" in page and "/api/shelters?bbox=" in page   # tojson escapes ł
