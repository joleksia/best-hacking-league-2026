"""Step 10: the MCP server offers the same tools with the same rules (Q2)."""
import io
import json
from datetime import datetime

import pytest

from v2 import clock, db, mcp_server, seed

NOW = datetime(2026, 12, 6, 12, 0, 0)


@pytest.fixture
def env(tmp_path):
    clock.set_now(NOW)
    conn = db.connect(tmp_path / "m.db")
    ids = seed.seed(conn, NOW)
    yield conn, ids
    clock.set_now(None)


def rpc(conn, method, params=None, mid=1):
    return mcp_server.handle(conn, {"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})


def test_lists_recipes_first_with_names_not_ids(env):
    conn, _ = env
    tools = rpc(conn, "tools/list")["result"]["tools"]
    names = [t["name"] for t in tools]
    assert names[:2] == ["ask", "state"] and names.index("release") < names.index("unassign")
    release = next(t for t in tools if t["name"] == "release")
    assert release["inputSchema"]["properties"]["person_ids"]["items"]["type"] == "string"
    assert "find_people" not in names                                          # read tools stay internal


def test_call_by_name_and_big_change_needs_force(env):
    conn, ids = env
    out = rpc(conn, "tools/call", {"name": "release", "arguments": {"person_ids": ["Marta Nowak"]}})["result"]
    assert not out["isError"] and "Marta Nowak released" in out["content"][0]["text"]
    out = rpc(conn, "tools/call", {"name": "delete_incident", "arguments": {"incident_id": "Powódź Nysa"}})["result"]
    assert out["isError"] and "BIG CHANGE" in out["content"][0]["text"]
    out = rpc(conn, "tools/call", {"name": "delete_incident", "arguments": {"incident_id": "Powódź Nysa", "force": True}})
    assert not out["result"]["isError"]


def test_stdio_loop(env, tmp_path):
    conn, _ = env
    stdin = io.StringIO('{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n'
                        '{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
                        'not json\n{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"state"}}\n')
    stdout = io.StringIO()
    mcp_server.serve(stdin, stdout, tmp_path / "m.db")
    lines = [json.loads(l) for l in stdout.getvalue().splitlines()]
    assert lines[0]["result"]["serverInfo"]["name"] == "lacznik-v2"
    assert lines[1]["error"]["code"] == -32700 and "Powódź Nysa" in lines[2]["result"]["content"][0]["text"]
