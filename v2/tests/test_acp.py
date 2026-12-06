"""The ACP agent over real stdio (as JetBrains Air starts it) and its registration in acp.json."""
import asyncio
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from v2 import approvals, db, seed

ROOT = Path(__file__).resolve().parents[2]
acp = pytest.importorskip("acp")


class _FakeModel(BaseHTTPRequestHandler):
    """A stand-in for Z.ai's OpenAI-compatible endpoint: the router, the answer and the translate prompts."""

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        system, user = body["messages"][0]["content"], body["messages"][-1]["content"]
        if "response_format" in body and "You are the interpreter" in system:
            out = ({"lang": "pl", "english": "delete the Nysa project", "kind": "goal", "recipe": "delete_incident",
                    "args": {"incident_id": "Nysa"}} if "usuń" in user else
                   {"lang": "pl", "english": "who is most tired?", "kind": "question"})
            content = json.dumps(out)
        elif "response_format" in body:                       # translate: echo the lines back
            try:
                content = json.dumps({"lines": json.loads(user)})
            except ValueError:
                content = json.dumps({"lines": [user]})
        else:
            content = "Najbardziej zmęczona jest Marta Nowak."
        data = json.dumps({"choices": [{"message": {"role": "assistant", "content": content},
                                        "finish_reason": "stop"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def model_url():
    srv = HTTPServer(("127.0.0.1", 0), _FakeModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_acp_agent_over_stdio(tmp_path, model_url):
    from acp import PROTOCOL_VERSION, spawn_agent_process
    from acp.schema import AllowedOutcome, RequestPermissionResponse, TextContentBlock

    conn = db.connect(tmp_path / "lacznik.db")
    ids = seed.seed(conn)
    with db.tx(conn):
        aid = approvals.propose(conn, "", {"item": "woda", "qty": 10}, "Test: request for water", kind="report")["approval_id"]
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    class Client:
        def __init__(self):
            self.text, self.asked, self.plans, self.tools = [], [], 0, []

        async def session_update(self, session_id, update, **kw):
            kind = getattr(update, "session_update", "")
            if kind == "agent_message_chunk":
                self.text.append(update.content.text)
            elif kind == "plan":
                self.plans += 1
            elif kind == "tool_call":
                self.tools.append(update.title)

        async def request_permission(self, session_id, tool_call, options, **kw):
            self.asked.append((tool_call.title, [o.option_id for o in options]))
            return RequestPermissionResponse(outcome=AllowedOutcome(outcome="selected", option_id=options[0].option_id))

    env = {k: v for k, v in os.environ.items() if k not in ("OPENROUTER_API_KEY", "ZAI_API_KEY")}
    env.update({"LACZNIK_ENV_FILE": "none", "LACZNIK_V2_DATA_DIR": str(tmp_path), "PYTHONPATH": str(ROOT),
                "ZAI_API_KEY": "test", "ZAI_BASE_URL": model_url, "LLM_PLANNER": "zai:glm-5.2",
                "LLM_VERIFIER_1": "zai:glm-5.2", "LLM_OFFLINE_MODEL": "off", "LLM_OFFLINE_VERIFIER": "off",
                "LACZNIK_ACP_USER": "Ewa Zielińska"})

    async def run():
        cl = Client()
        async with spawn_agent_process(lambda a: cl, sys.executable, "-m", "v2", "acp", env=env, cwd=str(ROOT)) as (c, _):
            init = await c.initialize(protocol_version=PROTOCOL_VERSION)
            assert init.agent_info.name == "lacznik"
            s = await c.new_session(cwd=str(ROOT), mcp_servers=[])
            say = lambda t: c.prompt(session_id=s.session_id, prompt=[TextContentBlock(type="text", text=t)])
            await say("/status")
            await say("/approvals")
            await say("/report")
            await say("kto jest najbardziej zmęczony?")
            await say("usuń projekt Nysa")
            await say("/verify")
        return cl

    cl = asyncio.run(asyncio.wait_for(run(), 90))
    text = "\n".join(cl.text)
    assert "Ewa Zielińska" in text and "Powódź Nysa" in text                      # /status as Ewa
    assert cl.asked[0][0].startswith(f"#{aid}") and cl.asked[0][1] == ["approve", "reject"]
    assert conn.execute("SELECT status FROM approvals WHERE id = ?", (aid,)).fetchone()[0] == "approved"
    assert "Najbardziej zmęczona jest Marta Nowak." in text                       # the model's answer
    assert any(t.startswith("router: question") for t in cl.tools) and cl.plans >= 3
    assert cl.asked[1][1] == ["force", "cancel"]                                   # big change → Force
    assert conn.execute("SELECT COUNT(*) FROM incidents WHERE id = ?", (ids["incident"],)).fetchone()[0] == 0
    assert "log chain intact" in text
    assert "PDF:" in text and list((tmp_path / "reports").glob("raport-*.pdf"))          # /report wrote the files


def test_install_acp_writes_and_merges(tmp_path):
    from v2 import acp_agent
    target = tmp_path / "acp.json"
    target.write_text(json.dumps({"agent_servers": {"Other": {"command": "x"}}, "keep": 1}))
    msg = acp_agent.install(user="Ewa Zielińska", path=str(target), python="/abs/.venv/bin/python")
    data = json.loads(target.read_text())
    assert data["keep"] == 1 and "Other" in data["agent_servers"]
    agent = data["agent_servers"]["Lacznik"]
    assert agent["command"] == "/abs/.venv/bin/python" and agent["args"] == ["-m", "v2", "acp"]
    assert agent["env"]["PYTHONPATH"] == str(ROOT) and agent["env"]["LACZNIK_ACP_USER"] == "Ewa Zielińska"
    assert Path(agent["env"]["LACZNIK_V2_DATA_DIR"]).is_absolute() and "Wrote" in msg
    target.write_text("{broken")
    acp_agent.install(path=str(target), python="/p")
    assert json.loads(target.read_text())["agent_servers"]["Lacznik"]["command"] == "/p"
    assert (tmp_path / "acp.json.bak").read_text() == "{broken"
