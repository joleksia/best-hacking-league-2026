"""Offline is detected, not switched: pull the network cable and the cloud models show as offline (6 Dec)."""
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from v2 import clock, db, seed
from v2.ai import llm, router
from v2.web.app import create_app


@pytest.fixture
def offline(monkeypatch):
    monkeypatch.setenv("ZAI_API_KEY", "k")
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("LLM_PLANNER", "zai:glm-5.2")
    monkeypatch.setenv("LLM_VERIFIER_1", "openrouter:qwen/qwen3.8-27b")
    monkeypatch.setenv("LLM_OFFLINE_MODEL", "ollama:qwen3:8b")
    monkeypatch.setattr(llm, "_down_until", {})
    monkeypatch.setattr(llm, "online", lambda: False)
    monkeypatch.setattr(llm, "reachable", lambda spec, **kw: True)


def test_offline_cloud_is_skipped_without_a_call(offline, monkeypatch):
    called = []

    def fake_call(spec, messages, *a, **kw):
        called.append(spec.label)
        return llm.Completion("{}", [], spec.label, 1)

    monkeypatch.setattr(llm, "call", fake_call)
    assert llm.chat("main", [{"role": "user", "content": "x"}]).model == "ollama:qwen3:8b"
    assert called == ["ollama:qwen3:8b"]                        # no failed cloud call first
    assert llm.mode("main") == "local"
    st = llm.status()
    assert st["online"] is False and [m["offline"] for m in st["main"]] == [True, False]
    assert "offline (no internet)" in llm.unavailable_reason("verifier")


def test_doctor_and_selftest_say_offline_not_error(offline, monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "call", lambda spec, *a, **kw: llm.Completion('{"kind": "question"}', [], spec.label, 1))
    rep = llm.doctor()
    assert rep["main"][0]["result"] == "offline: no internet connection"
    conn = db.connect(tmp_path / "o.db")
    seed.seed(conn)
    ewa = dict(conn.execute("SELECT * FROM people WHERE role = 'supervisor' ORDER BY id LIMIT 1").fetchone())
    res = {r["model"]: r["result"] for r in router.selftest(conn, ewa)}
    assert res["zai:glm-5.2"] == "offline: no internet connection" and res["ollama:qwen3:8b"].startswith("ok")


def test_dns_failure_is_described_as_offline():
    import httpx
    e = httpx.ConnectError("[Errno 8] nodename nor servname provided, or not known")
    assert llm.describe_error(e).startswith("offline")
    assert llm.describe_error(httpx.ReadTimeout("x")).startswith("timeout")


def test_settings_show_offline_and_no_outage_button(offline, tmp_path):
    now = datetime(2026, 12, 6, 12, 0, 0)
    clock.set_now(now)
    path = tmp_path / "s.db"
    conn = db.connect(path)
    ids = seed.seed(conn, now)
    client = TestClient(create_app(path, run_autopilot=False))
    client.post("/login", data={"person_id": ids["ewa"], "pin": "1234"})
    page = client.get("/settings").text
    assert "offline: brak internetu" in page and "cloud_off" not in page and "Symuluj" not in page
    assert 'data-ai="local"' in client.get("/").text
    clock.set_now(None)


def test_online_check_can_be_turned_off(monkeypatch):
    monkeypatch.setenv("LACZNIK_NET_CHECK", "0")
    assert llm.online() is True
