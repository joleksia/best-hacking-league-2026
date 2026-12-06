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
    db.set_setting(conn, "autonomy", "manual")
    proposals.settle(ctx, [p])  # manual mode -> pending, asked through ACP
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

    from lacznik.ai import llm, pipeline, proposals
    from .conftest import FakeLLM, act, staff
    conn = db.connect(db_path)
    db.set_setting(conn, "autonomy", "manual")
    monkeypatch.setattr(llm, "available", lambda role: role == "planner")
    from lacznik.services import projects as prj
    task = next(x for x in prj.tasks(conn, None, open_only=True)
                if x["status"] == "open" and any(c["eligible"] for c in prj.candidates_for_task(conn, x["id"], limit=50)))
    # steps where the AI chooses who: in manual mode they wait as one plan
    intent = act(("assign_task", {"task": f"task #{task['id']}"}), ("swap_shift", {"from_person": "Anna Kowalska"}),
                 lang="en")
    monkeypatch.setattr(llm, "chat", FakeLLM(intent))
    res = pipeline.run(conn, "Fire at The Tide, 8 missing, send water", staff(conn), session_id=f"web-{staff(conn)['id']}")
    ids = sorted(p["id"] for p in res["proposals"])
    _login(client, "Ewa Zielińska")
    page = client.get("/approvals").text
    assert f'action="/plans/{res["run_id"]}/approve"' in page and page.count('name="ids"') == 2
    trace_page = client.get(f"/ai/runs/{res['run_id']}")
    assert trace_page.status_code == 200 and "Fire at The Tide" in trace_page.text
    data = client.get(f"/ai/runs/{res['run_id']}.json").json()
    assert {s["kind"] for s in data["steps"]} >= {"understand", "resolve", "decide", "plan", "proposal", "verify",
                                                  "decision", "answer"}
    # the chat cards: what waits survives page changes, and approving one card leaves the other waiting
    hist = client.get("/api/assistant/history").json()
    assert sorted(p["id"] for p in hist["pending"]) == ids
    one = client.post(f"/api/proposals/{ids[1]}/approve").json()
    assert one["proposal"]["status"] == "executed", one
    assert [p["id"] for p in client.get("/api/assistant/history").json()["pending"]] == [ids[0]]
    db.update(conn, "proposals", ids[1], {"status": "pending"})          # back to the original state for the plan test
    assert client.get("/ai/runs").status_code == 200
    # approve only the first step: it runs, the unticked one is rejected, nothing is left waiting
    r = client.post(f"/plans/{res['run_id']}/approve", data={"ids": [str(ids[0])]}, follow_redirects=False)
    assert r.status_code == 303
    status = {p["id"]: p["status"] for p in proposals.listing(conn, run_id=res["run_id"])}
    assert status == {ids[0]: "executed", ids[1]: "rejected"}, status
    assert _json.loads(db.row(conn, "SELECT verdicts FROM proposals WHERE id = ?", (ids[0],))["verdicts"])
    conn.close()


def test_autopilot_switch_supervisors_and_ai_log_in_settings(client, db_path):
    from lacznik.ai import proposals
    from lacznik.services import projects as prj
    _login(client, "Ewa Zielińska")
    conn = db.connect(db_path)
    assert proposals.autonomy(conn) == "auto"                     # autopilot is the default
    assert 'action="/autopilot/toggle"' in client.get("/").text
    client.post("/autopilot/toggle", follow_redirects=False)
    assert proposals.autonomy(conn) == "manual"
    client.post("/autopilot/toggle", follow_redirects=False)
    assert proposals.autonomy(conn) == "auto"
    pid_ = prj.default_project_id(conn)
    tomasz = db.scalar(conn, "SELECT id FROM people WHERE full_name = 'Tomasz Wójcik'")
    client.post(f"/projects/{pid_}/supervisors", data={"person_id": str(tomasz)}, follow_redirects=False)
    assert tomasz in {s["id"] for s in prj.supervisors(conn, pid_)}
    assert "Tomasz Wójcik" in client.get(f"/projects/{pid_}").text
    assert 'href="/ai/runs"' in client.get("/settings").text
    page = client.get("/assistant").text
    assert 'action="/assistant/project"' in page
    client.post("/assistant/project", data={"project_id": str(pid_)}, follow_redirects=False)
    assert db.get_setting(conn, f"session_project:web-{db.scalar(conn, 'SELECT id FROM people WHERE full_name = ?', ('Ewa Zielińska',))}") == str(pid_)
    _login(client, "Ołeh Kowalenko")
    assert client.post("/autopilot/toggle", follow_redirects=False).status_code == 403
    conn.close()


def test_cloud_switch_keeps_the_local_model_before_rule_mode(client, monkeypatch, db_path):
    monkeypatch.setenv("LLM_OFFLINE_MODEL", "ollama:qwen3:8b")
    _login(client, "Tomasz Wójcik")
    client.post("/settings/offline", data={"on": "1"})
    st = client.get("/api/status").json()
    assert st["mode"] == "local" and st["model"] == "ollama:qwen3:8b"
    conn = db.connect(db_path)
    assert db.get_setting(conn, "cloud_off") == "1" and db.get_setting(conn, "ai_mode", "auto") == "auto"
    client.post("/settings/offline", data={"on": "0"})
    assert db.get_setting(conn, "cloud_off") == "0"
    conn.close()


def test_floating_assistant_on_every_page(client):
    _login(client, "Tomasz Wójcik")
    for path in ["/", "/map", "/people", "/approvals", "/settings"]:
        page = client.get(path).text
        assert 'id="qa-fab"' in page and "/static/js/quick_assistant.js" in page, path
    assert 'id="qa-fab"' not in client.get("/assistant").text        # the full page has its own chat
    assert client.get("/api/assistant/history").json() == {"messages": []} or "messages" in client.get("/api/assistant/history").json()
    assert client.get("/static/js/quick_assistant.js").status_code == 200


def test_ai_tools_doc_is_up_to_date():
    from lacznik.ai import tools_doc
    assert tools_doc.DOC_PATH.read_text(encoding="utf-8") == tools_doc.render(), \
        "docs/AI_TOOLS.md is out of date: run `python -m lacznik tools-doc`"


def test_speech_chain_falls_back_to_a_voice_note(client, db_path, monkeypatch, tmp_path):
    from lacznik.services import speech
    monkeypatch.setattr(speech, "VOICE_DIR", tmp_path / "voice")
    monkeypatch.setenv("STT_LOCAL", "whispercpp:http://127.0.0.1:9")      # nothing listens there
    assert [e["engine"] for e in speech.status()][1] == "whispercpp:http://127.0.0.1:9"
    monkeypatch.setenv("STT_LOCAL", "auto")
    assert "whispercpp:http://127.0.0.1:2022" in [e["engine"] for e in speech.status()]   # common local ports tried
    monkeypatch.setenv("STT_LOCAL", "whispercpp:http://127.0.0.1:9")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    labels = [e["engine"] for e in speech.status()]
    assert labels[0] == "openrouter:google/gemini-3.1-flash-lite" and labels[-1] == "—"
    _login(client, "Tomasz Wójcik")
    wav = b"RIFF" + (36 + 32000).to_bytes(4, "little") + b"WAVEfmt " + bytes(24) + b"data" + bytes(32000)
    res = client.post("/api/assistant/voice", files={"audio": ("audio.wav", wav, "audio/wav")}).json()
    assert res["tier"] == "voice_note" and res["text"] == "" and len(res["errors"]) == 2
    assert client.get(res["note"]["url"]).status_code == 200                 # supervisors can play it
    conn = db.connect(db_path)
    assert db.scalar(conn, "SELECT COUNT(*) FROM log WHERE text LIKE 'Notatka głosowa%'") == 1
    conn.close()
    # an engine that answers wins, and the order is cloud first, then local
    calls = []
    monkeypatch.setattr(speech, "engines", lambda off=False: [
        ("cloud", "c", lambda w, lg, f: calls.append("c") or ""), ("local", "l", lambda w, lg, f: calls.append("l") or "Ola przyszła")])
    res = client.post("/api/assistant/voice", files={"audio": ("audio.wav", wav, "audio/wav")}).json()
    assert res["text"] == "Ola przyszła" and res["tier"] == "local" and calls == ["c", "l"]
    assert 'id="qa-mic"' in client.get("/").text and "voice.js" in client.get("/assistant").text


def test_mcp_server_lists_actions_with_names_and_routes_writes_through_the_checks(db_path):
    import io
    import json as _json

    from lacznik import mcp_server
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "fatigue_board", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "act_swap_shift", "arguments": {"from_person": "Anna Kowalska"}}}]
    out = io.StringIO()
    mcp_server.serve(io.StringIO("\n".join(_json.dumps(m) for m in msgs) + "\n"), out)
    replies = {r["id"]: r for r in map(_json.loads, out.getvalue().splitlines())}
    assert set(replies) == {1, 2, 3, 4}                                     # the notification got no reply
    assert replies[1]["result"]["serverInfo"]["name"] == "lacznik"
    names = {t["name"] for t in replies[2]["result"]["tools"]}
    assert {"ask", "situation", "act_swap_shift", "act_create_person", "act_fill_shifts"} <= names
    swap = next(t for t in replies[2]["result"]["tools"] if t["name"] == "act_swap_shift")
    assert "to_person" in swap["inputSchema"]["properties"] and not any(k.endswith("_id") for k in swap["inputSchema"]["properties"])
    assert "Anna Kowalska" in replies[3]["result"]["content"][0]["text"]
    text = replies[4]["result"]["content"][0]["text"]
    conn = db.connect(db_path)
    p = db.row(conn, "SELECT * FROM proposals ORDER BY id DESC LIMIT 1")
    assert p["tool"] == "swap_shift" and p["source"] == "assistant" and f"#{p['id']}" in text   # same checks, same log
    assert db.scalar(conn, "SELECT source FROM ai_runs WHERE run_id = ?", (p["run_id"],)) == "mcp"
    conn.close()


def test_whispercpp_inference_path_is_discovered(monkeypatch):
    """A whisper.cpp server started with another --inference-path answers 404 on /inference: the path is read
    from its start page and remembered."""
    import httpx

    from lacznik.services import speech
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path))
        if req.method == "GET" and req.url.path == "/":
            return httpx.Response(200, text='<form action="/v1/audio/transcriptions" method="POST">')
        if req.url.path == "/v1/audio/transcriptions":
            assert b'name="language"' in req.content and b"auto" in req.content     # detect, not English
            return httpx.Response(200, json={"text": " Kacper nie przyszedł "})
        return httpx.Response(404, text=f"File Not Found ({req.url.path})")
    real = httpx.Client
    monkeypatch.setattr(speech.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    speech._wcpp_found.clear()
    assert speech._whispercpp("http://127.0.0.1:2022", b"RIFF....", None) == "Kacper nie przyszedł"
    assert ("POST", "/inference") in calls and ("GET", "/") in calls
    calls.clear()
    assert speech._whispercpp("http://127.0.0.1:2022", b"RIFF....", None) == "Kacper nie przyszedł"
    assert calls == [("POST", "/v1/audio/transcriptions")]                    # remembered
