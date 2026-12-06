"""The .env loader (v2/config.py), the honest AI badge and the command line."""
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from v2 import clock, config, db, seed
from v2.ai import llm
from v2.web.app import create_app


def test_parse_env_handles_comments_quotes_and_export():
    text = """
# comment line
ZAI_API_KEY=abc123
LACZNIK_AUTOPILOT=1                 # background autopilot
QUOTED="value with # hash"
SINGLE='x y'
export LLM_PLANNER=zai:glm-5.2
URL=http://host:2022/path#frag
EMPTY=
not a line
"""
    env = config.parse_env(text)
    assert env["ZAI_API_KEY"] == "abc123"
    assert env["LACZNIK_AUTOPILOT"] == "1"
    assert env["QUOTED"] == "value with # hash"
    assert env["SINGLE"] == "x y"
    assert env["LLM_PLANNER"] == "zai:glm-5.2"
    assert env["URL"] == "http://host:2022/path#frag"          # '#' without a space before it is part of the value
    assert env["EMPTY"] == ""
    assert "not" not in env


def test_load_env_never_overrides_the_real_environment(tmp_path):
    root, local = tmp_path / ".env", tmp_path / "v2.env"
    root.write_text("ZAI_API_KEY=from-root\nLLM_PLANNER=zai:glm-5.2\nSTT_LOCAL=whispercpp:http://127.0.0.1:2022\n")
    local.write_text("LLM_PLANNER=ollama:qwen3:8b\n")
    environ = {"ZAI_API_KEY": "from-shell"}
    read = config.load_env([root, local, tmp_path / "missing.env"], environ)
    assert read == [str(root), str(local)]
    assert environ["ZAI_API_KEY"] == "from-shell"               # the shell wins
    assert environ["LLM_PLANNER"] == "ollama:qwen3:8b"          # a later file overrides an earlier file
    assert environ["STT_WHISPERCPP_URL"] == "http://127.0.0.1:2022"   # v1 name translated


def test_compat_keeps_an_explicit_v2_name():
    environ = {"STT_LOCAL": "whispercpp:http://a:1", "STT_WHISPERCPP_URL": "http://b:2"}
    config.compat(environ)
    assert environ["STT_WHISPERCPP_URL"] == "http://b:2"


def test_v1_only_names_are_reported():
    assert config.v1_only_set({"LLM_REPORTER": "zai:glm-5.2", "LLM_PLANNER": "x", "STT_LOCAL": "auto"}) == [
        "LLM_REPORTER", "STT_LOCAL"]
    assert config.v1_only_set({"STT_LOCAL": "whispercpp:http://x"}) == []


def test_env_file_none_skips_every_file(monkeypatch):
    monkeypatch.setenv("LACZNIK_ENV_FILE", "none")
    assert config._files() == []


# ---------------------------------------------------------------- the header badge
@pytest.fixture
def client(tmp_path):
    now = datetime(2026, 12, 6, 12, 0, 0)
    clock.set_now(now)
    path = tmp_path / "c.db"
    conn = db.connect(path)
    ids = seed.seed(conn, now)
    c = TestClient(create_app(path, run_autopilot=False))
    c.post("/login", data={"person_id": ids["ewa"], "pin": "1234"})
    yield c, conn
    clock.set_now(None)


def test_badge_says_none_when_no_model_can_answer(client, monkeypatch):
    c, _ = client
    monkeypatch.setattr(llm, "mode", lambda role="main": "none")
    page = c.get("/assistant").text
    assert 'data-ai="none"' in page and "AI: brak, formularze" in page


def test_badge_says_cloud_or_local_from_the_model_layer(client, monkeypatch):
    c, _ = client
    monkeypatch.setattr(llm, "mode", lambda role="main": "cloud")
    assert 'data-ai="cloud"' in c.get("/").text
    monkeypatch.setattr(llm, "mode", lambda role="main": "local")
    assert 'data-ai="local"' in c.get("/").text


def test_mode_skips_unreachable_local_and_keyless_cloud(monkeypatch):
    monkeypatch.delenv("ZAI_API_KEY", raising=False)
    monkeypatch.setenv("LLM_PLANNER", "zai:glm-5.2")
    monkeypatch.setenv("LLM_OFFLINE_MODEL", "ollama:qwen3:8b")
    monkeypatch.setattr(llm, "reachable", lambda spec, **kw: not spec.local)
    assert llm.mode("main") == "none"
    monkeypatch.setattr(llm, "reachable", lambda spec, **kw: True)
    assert llm.mode("main") == "local"
    monkeypatch.setenv("ZAI_API_KEY", "k")
    assert llm.mode("main") == "cloud"
    llm.set_force_offline(True)
    try:
        assert llm.mode("main") == "local"                       # outage switch: cloud skipped
    finally:
        llm.set_force_offline(False)


# ---------------------------------------------------------------- the command line
def test_cli_verify_and_doctor(tmp_path, monkeypatch, capsys):
    from v2 import __main__ as cli
    monkeypatch.setenv("LACZNIK_ENV_FILE", "none")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    conn = db.connect(tmp_path / "lacznik.db")
    seed.seed(conn)
    conn.close()
    assert cli.main(["verify"]) == 0
    assert "log chain intact" in capsys.readouterr().out
    monkeypatch.setattr(llm, "doctor", lambda: {"main": [{"model": "zai:glm-5.2", "result": "ok", "latency_ms": 5}],
                                                "verifier": [{"model": "x", "result": "missing API key or base URL"}]})
    monkeypatch.setenv("STT_WHISPERCPP_URL", "off")
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "zai:glm-5.2: ok" in out and "the assistant can answer" in out
    monkeypatch.setattr(llm, "doctor", lambda: {"main": [{"model": "zai:glm-5.2", "result": "error: HTTP 401"}]})
    assert cli.main(["doctor"]) == 1
    assert "NO main model answered" in capsys.readouterr().out
