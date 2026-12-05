"""Shared fixtures: a demo database built once per session and copied for every test."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from lacznik import config, db


@pytest.fixture(scope="session")
def template_db(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("tpl") / "template.db"
    old = config.DB_PATH
    config.DB_PATH = path
    try:
        conn = db.connect(path)
        db.init_db(conn)
        from lacznik import seed
        seed.seed(conn)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()
    finally:
        config.DB_PATH = old
    return path


@pytest.fixture()
def db_path(template_db, tmp_path, monkeypatch) -> Path:
    path = tmp_path / "test.db"
    shutil.copy(template_db, path)
    monkeypatch.setattr(config, "DB_PATH", path)
    monkeypatch.setattr(config, "BACKUP_DIR", tmp_path / "backups")
    from lacznik.ai import llm
    llm._down_until.clear()
    llm._last.clear()
    llm.set_force_offline(False)
    for var in ("OPENROUTER_API_KEY", "ZAI_API_KEY", "LLM_PLANNER", "LLM_VERIFIER_1", "LLM_VERIFIER_2", "LLM_REPORTER"):
        monkeypatch.delenv(var, raising=False)
    return path


@pytest.fixture()
def conn(db_path):
    c = db.connect(db_path)
    yield c
    c.close()


def pid(conn, name: str) -> int:
    return db.scalar(conn, "SELECT id FROM people WHERE full_name = ?", (name,))


def shift_id(conn, title: str) -> int:
    return db.scalar(conn, "SELECT id FROM shifts WHERE title = ?", (title,))


def staff(conn, name: str = "Ewa Zielińska") -> dict:
    from lacznik.services import people
    return {**people.get_person(conn, pid(conn, name)), "is_ai": False}


class FakeLLM:
    """Scripted stand-in for llm.chat: router, agent tool calls, verifiers, reporter."""

    def __init__(self, agent_script, verdicts=None, router=("people",), report=None):
        self.agent_script = list(agent_script)  # list of callables(messages) -> Completion
        self.verdicts = verdicts or {}           # {"verifier_1": "approve"|"reject"|...}
        self.router = list(router)
        self.report = report
        self.calls: list[tuple[str, int]] = []

    def __call__(self, role, messages, tools=None, json_mode=False, temperature=0.2, max_tokens=1500):
        from lacznik.ai import llm
        self.calls.append((role, len(messages)))
        sys = messages[0]["content"] if messages and messages[0]["role"] == "system" else ""
        if role == "planner" and json_mode and "Choose which agents" in sys:
            return llm.Completion(json.dumps({"agents": self.router, "language": "pl"}), [], "fake:router", 1)
        if role in ("verifier_1", "verifier_2") and "safety verifier" in sys:
            payload = json.loads(messages[1]["content"])
            v = self.verdicts.get(role, "approve")
            return llm.Completion(json.dumps({"reviews": [{"id": p["id"], "verdict": v, "reason": f"{role} says {v}"}
                                                          for p in payload["proposals"]]}), [], f"fake:{role}", 1)
        if role in ("verifier_1", "verifier_2") and "report summary" in sys:
            payload = json.loads(messages[1]["content"])
            return llm.Completion(json.dumps({"results": [{"n": x["n"], "supported": True, "reason": "ok"}
                                                          for x in payload]}), [], f"fake:{role}", 1)
        if role == "reporter":
            return llm.Completion(json.dumps(self.report), [], "fake:reporter", 1)
        if role == "planner" and tools:
            step = self.agent_script.pop(0) if self.agent_script else (lambda m: llm.Completion("Gotowe.", [], "fake", 1))
            return step(messages)
        return llm.Completion("{}", [], "fake:other", 1)


def tool_call(name: str, args: dict, call_id: str = "c1"):
    from lacznik.ai import llm
    return llm.ToolCall(call_id, name, args, json.dumps(args))
