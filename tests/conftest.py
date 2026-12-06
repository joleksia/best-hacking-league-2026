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
    for var in ("OPENROUTER_API_KEY", "ZAI_API_KEY", "LLM_PLANNER", "LLM_VERIFIER_1", "LLM_VERIFIER_2", "LLM_REPORTER",
                "OLLAMA_API_KEY", "OLLAMA_BASE_URL"):
        monkeypatch.delenv(var, raising=False)
    # tests never call a real local server; the offline (Ollama) step is tested explicitly
    monkeypatch.setenv("LLM_OFFLINE_MODEL", "off")
    monkeypatch.setenv("LLM_OFFLINE_VERIFIER", "off")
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
    """Scripted stand-in for llm.chat: the understanding step (intent JSON), answers from facts, verifiers,
    reporter. `intent` is a dict or a callable(messages) -> dict."""

    def __init__(self, intent=None, verdicts=None, report=None, answer="Odpowiedź z faktów."):
        self.intent = intent
        self.verdicts = verdicts or {}           # {"verifier_1": "approve"|"reject"|...}
        self.report = report
        self.answer = answer
        self.calls: list[tuple[str, int]] = []
        self.prompts: list[str] = []             # system prompts of the understanding step
        self.facts: list[str] = []               # what the answer step was given

    def __call__(self, role, messages, tools=None, json_mode=False, temperature=0.2, max_tokens=1500):
        from lacznik.ai import llm
        self.calls.append((role, len(messages)))
        sys = messages[0]["content"] if messages and messages[0]["role"] == "system" else ""
        if role == "planner" and json_mode and "turn each message into JSON" in sys:
            self.prompts.append(sys)
            data = self.intent(messages) if callable(self.intent) else self.intent
            return llm.Completion(json.dumps(data or {"kind": "chat", "reply": "Cześć!"}), [], "fake:planner", 1)
        if role == "planner" and "answer a question from a crisis coordinator" in sys:
            self.facts.append(messages[1]["content"])
            return llm.Completion(self.answer, [], "fake:planner", 1)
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
        return llm.Completion("{}", [], "fake:other", 1)


def act(*actions, lang="pl", reply="Rozumiem."):
    """An intent with the given actions: act(("swap_shift", {"from_person": "Anna"}), ...)."""
    return {"language": lang, "kind": "act", "reply": reply,
            "actions": [{"action": a, "args": args} for a, args in actions]}


def tool_call(name: str, args: dict, call_id: str = "c1"):
    from lacznik.ai import llm
    return llm.ToolCall(call_id, name, args, json.dumps(args))
