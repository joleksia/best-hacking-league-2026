"""Reports, shelters data, translations, web app and the ACP agent."""
from __future__ import annotations

import asyncio
import io
import os
import re
import string
import sys
import zipfile
from pathlib import Path

import pytest

from lacznik import config, db
from lacznik.services import reports as rep
from lacznik.services import shelters as shl

ROOT = Path(__file__).resolve().parents[1]


def test_report_pdf_and_csv(conn):
    from lacznik.ai import reporter
    project = db.scalar(conn, "SELECT id FROM projects WHERE status = 'active'")
    for lang in ("pl", "uk"):
        s = reporter.generate(conn, project, lang, use_ai=False)
        data = rep.collect(conn, project, lang, {"sentences": s["sentences"], "method": s["method"]})
        pdf = rep.pdf(data)
        assert pdf[:5] == b"%PDF-" and len(pdf) > 5000
        z = zipfile.ZipFile(io.BytesIO(rep.csv_zip(data)))
        names = set(z.namelist())
        assert {"summary.csv", "log.csv", "communications.csv", "task_log.csv", "status_updates.csv", "stock.csv",
                "forecast.csv", "reservations.csv", "assets.csv", "sites.csv", "tasks.csv"} <= names
        assert z.read("log.csv").startswith("﻿".encode())


def test_official_psp_csv_format_is_parsed():
    sample = ("﻿Identyfikator publiczny,Nazwa,Rodzaj obiektu,Opis ogolny,Gmina,Powiat,Wojewodztwo,"
              "Szerokosc geograficzna,Dlugosc geograficzna,Adres,Dostepnosc\r\n"
              "OZO-6D94271C9708,Miejsce ochronne,Obiekt ochrony ludności,,Otmuchów,pow. nyski,opolskie,"
              "50.412254848596,17.1544466939522,\"53, Piotrowice Nyskie\",Na żądanie\r\n")
    records, source = shl.parse(sample.lstrip("﻿"), "official-csv:test")
    assert records[0][0] == "OZO-6D94271C9708" and records[0][3] == "53, Piotrowice Nyskie"
    assert records[0][6] == "opolskie" and records[0][7] == "Na żądanie"


def test_shelter_map_queries(conn):
    country = shl.query_bbox(conn, 49.0, 14.0, 55.0, 24.2, 6)
    assert country["mode"] == "clusters" and country["total"] > 80000
    street = shl.query_bbox(conn, 52.18, 21.00, 52.20, 21.04, 15)
    assert street["mode"] == "points" and all(52.18 <= p["lat"] <= 52.20 for p in street["points"])
    near = shl.search(conn, near_lat=52.1935, near_lon=21.0345, radius_km=1)
    assert near == sorted(near, key=lambda r: r["distance_km"]) and all(r["distance_km"] <= 1 for r in near)


def test_translations_complete_and_consistent():
    from lacznik.i18n import T
    from lacznik.i18n_ui import UI
    fmt = string.Formatter()
    for table in (T, UI):
        for key, values in table.items():
            assert len(values) == 4 and all(values), key
            fields = [sorted({f[1] for f in fmt.parse(v) if f[1]}) for v in values]
            assert all(f == fields[0] for f in fields), key
    known = set(T) | set(UI)
    used: set[str] = set()
    for p in (ROOT / "lacznik").rglob("*"):
        if p.suffix in (".py", ".html", ".js") and "vendor" not in p.parts:
            text = p.read_text(encoding="utf-8")
            used |= set(re.findall(r"""_\(\s*['"]([a-z0-9_]+[a-z0-9])['"]""", text))
            used |= set(re.findall(r"""\bt\(\s*['"]([a-z0-9_]+[a-z0-9])['"]""", text))
    assert not (used - known - {"zoneinfo"}), sorted(used - known)


# ---------------------------------------------------------------- web
@pytest.fixture()
def client(db_path, monkeypatch):
    monkeypatch.setattr(config, "AUTOPILOT_ENABLED", False)
    from fastapi.testclient import TestClient

    from lacznik.web.app import app
    with TestClient(app) as c:
        yield c


def _login(client, name):
    page = client.get("/login").text
    person = re.search(r'<option value="(\d+)">' + re.escape(name), page).group(1)
    r = client.post("/login", data={"person_id": person, "pin": "1234", "lang": "en"}, follow_redirects=False)
    assert r.status_code == 303
    return person


def test_web_pages_and_permissions(client):
    _login(client, "Ewa Zielińska")
    for path in ["/", "/map", "/projects/2", "/projects/2/shifts", "/logistics", "/people", "/org", "/trainings",
                 "/approvals", "/log", "/settings", "/assistant", "/me"]:
        r = client.get(path)
        assert r.status_code == 200, path
    assert client.get("/projects/2/report.pdf").content[:5] == b"%PDF-"
    client.cookies.clear()
    _login(client, "Ołeh Kowalenko")
    assert client.get("/people").status_code == 403
    assert client.get("/settings").status_code == 403
    assert client.get("/me").status_code == 200


def test_wrong_pin_is_refused(client):
    page = client.get("/login").text
    person = re.search(r'<option value="(\d+)">Ewa', page).group(1)
    r = client.post("/login", data={"person_id": person, "pin": "0000", "lang": "pl"}, follow_redirects=False)
    assert "lz_session" not in r.cookies


def test_assistant_api_in_rule_mode(client):
    import time
    _login(client, "Tomasz Wójcik")
    run = client.post("/api/assistant", json={"message": "status?"}).json()["run_id"]
    for _ in range(50):
        d = client.get(f"/api/assistant/{run}").json()
        if d["done"]:
            break
        time.sleep(0.1)
    assert d["done"] and d["result"]["mode"] == "rules"


def test_offline_switch_and_volunteer_flow(client):
    _login(client, "Tomasz Wójcik")
    client.post("/settings/offline", data={"on": "1"})
    assert client.get("/api/status").json()["mode"] == "rules"
    client.post("/settings/offline", data={"on": "0"})
    client.cookies.clear()
    _login(client, "Ołeh Kowalenko")
    assert client.post("/me/checkin", data={}, follow_redirects=False).status_code == 303
    assert client.post("/me/fatigue", data={"level": "4"}, follow_redirects=False).status_code == 303
    assert client.post("/me/checkout", follow_redirects=False).status_code == 303


# ---------------------------------------------------------------- ACP
def test_acp_agent_over_stdio(db_path, conn):
    from acp import PROTOCOL_VERSION, spawn_agent_process
    from acp.schema import AllowedOutcome, RequestPermissionResponse, TextContentBlock

    from lacznik.ai import proposals
    from lacznik.ai.tools import ToolContext
    from lacznik.services.people import SYSTEM_ACTOR

    from .conftest import pid, shift_id
    ctx = ToolContext(conn=conn, actor=SYSTEM_ACTOR, project_id=2, run_id="t", source="chat", request_text="t")
    p = proposals.create(ctx, "swap_shift", {"shift_id": shift_id(conn, "Punkt medyczny — noc"),
                                             "from_person_id": pid(conn, "Anna Kowalska"),
                                             "to_person_id": pid(conn, "Ołeh Kowalenko"), "reason": "t"}, "t", "people")
    proposals.settle(ctx, [p])  # no verifiers -> pending
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    class Client:
        def __init__(self):
            self.text, self.asked = [], []

        async def session_update(self, session_id, update, **kw):
            if getattr(update, "session_update", "") == "agent_message_chunk":
                self.text.append(update.content.text)

        async def request_permission(self, session_id, tool_call, options, **kw):
            self.asked.append(tool_call.title)
            return RequestPermissionResponse(outcome=AllowedOutcome(outcome="selected", option_id="approve"))

    async def run():
        cl = Client()
        env = {**os.environ, "LACZNIK_DB": str(db_path), "PYTHONPATH": str(ROOT)}
        async with spawn_agent_process(lambda a: cl, sys.executable, "-m", "lacznik", "acp", env=env, cwd=str(ROOT)) as (c, _):
            init = await c.initialize(protocol_version=PROTOCOL_VERSION)
            assert init.agent_info.name == "lacznik"
            s = await c.new_session(cwd=str(ROOT), mcp_servers=[])
            await c.prompt(session_id=s.session_id, prompt=[TextContentBlock(type="text", text="/status")])
            await c.prompt(session_id=s.session_id, prompt=[TextContentBlock(type="text", text="/approvals")])
        return cl
    cl = asyncio.run(asyncio.wait_for(run(), 90))
    assert any("Miejsca" in t or "Sites" in t for t in cl.text)
    assert cl.asked and "Anna Kowalska" in cl.asked[0]
    assert db.scalar(conn, "SELECT status FROM proposals WHERE id = ?", (p["id"],)) == "executed"


def test_plan_page_one_decision_and_trace_page(client, db_path, monkeypatch):
    import json as _json

    from lacznik.ai import agents, llm, proposals
    from .conftest import FakeLLM, staff, tool_call
    conn = db.connect(db_path)
    monkeypatch.setattr(llm, "available", lambda role: role == "planner")
    script = [lambda m: llm.Completion("Plan.", [
        tool_call("create_task", {"title": "Pożar The Tide — poszukiwania", "severity": 5, "reason": "fire"}),
        tool_call("create_task", {"title": "Dostawa wody i apteczek do The Tide", "severity": 4, "reason": "supplies"},
                  "c2")], "fake", 1), lambda m: llm.Completion("Gotowe.", [], "fake", 1)]
    monkeypatch.setattr(llm, "chat", FakeLLM(script, router=("operations",)))
    res = agents.run(conn, "Fire at The Tide, 8 missing, send water", staff(conn))
    ids = sorted(p["id"] for p in res["proposals"])
    _login(client, "Ewa Zielińska")
    page = client.get("/approvals").text
    assert f'action="/plans/{res["run_id"]}/approve"' in page and page.count('name="ids"') == 2
    trace_page = client.get(f"/ai/runs/{res['run_id']}")
    assert trace_page.status_code == 200 and "Fire at The Tide" in trace_page.text
    data = client.get(f"/ai/runs/{res['run_id']}.json").json()
    assert {s["kind"] for s in data["steps"]} >= {"route", "proposal", "verify", "decision", "answer"}
    assert client.get("/ai/runs").status_code == 200
    # approve only the first step: it runs, the unticked one is rejected, nothing is left waiting
    r = client.post(f"/plans/{res['run_id']}/approve", data={"ids": [str(ids[0])]}, follow_redirects=False)
    assert r.status_code == 303
    status = {p["id"]: p["status"] for p in proposals.listing(conn, run_id=res["run_id"])}
    assert status == {ids[0]: "executed", ids[1]: "rejected"}, status
    assert _json.loads(db.row(conn, "SELECT verdicts FROM proposals WHERE id = ?", (ids[0],))["verdicts"])
    conn.close()
