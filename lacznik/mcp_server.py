"""MCP server (Model Context Protocol, stdio): Łącznik's actions for any MCP client.

    python -m lacznik mcp            # JetBrains AI Assistant, Claude Desktop, any MCP host

Tools offered:
  ask              a message in plain language → the whole pipeline (understand, decide, check, act)
  <read tool>      every read tool (situation, fatigue_board, stock_status, …): facts, read-only
  act_<action>     every action of the catalog with NAME slots (person, shift, item…), not ids; empty
                   decidable slots are filled by the decision models

The client's model gets no shortcut: every write is a proposal that goes through name resolution,
the decision models, the code guard, the verifier and the autonomy policy, and lands in the
hash-chained log and the decision trace, exactly like the web chat. The server acts as the
supervisor named in LACZNIK_MCP_USER (default: the first active supervisor).

The protocol is JSON-RPC 2.0, one message per line; no SDK is needed.
"""
from __future__ import annotations

import json
import logging
import os
import sys
from typing import Any

from . import __version__, db
from .ai import pipeline, understand
from .ai.intents import Action, catalog
from .ai.tools import REGISTRY, ToolContext, compact, run_read
from .services import ServiceError
from .services import projects as prj

log = logging.getLogger("lacznik.mcp")
PROTOCOL = "2025-06-18"
INSTRUCTIONS = ("Łącznik coordinates shelters, volunteers and supplies in a crisis. Use `ask` for anything in plain "
                "language, read tools for facts, act_* tools to propose changes with NAMES (people, shifts, items), "
                "never ids. Leave slots marked 'chosen by the system' empty: decision models pick the best eligible "
                "person, the shift, the warehouse and the quantity. Every change is checked by rules and a verifier "
                "and may wait for a human approval.")


def _actor(conn) -> dict:
    name = os.environ.get("LACZNIK_MCP_USER", "").strip()
    row = None
    if name:   # a person id or a full name
        row = db.row(conn, "SELECT * FROM people WHERE (id = ? OR full_name = ?) AND active = 1 AND role = 'supervisor'",
                     (int(name) if name.isdigit() else -1, name))
    row = row or db.row(conn, "SELECT * FROM people WHERE active = 1 AND role = 'supervisor' ORDER BY id LIMIT 1")
    if not row:
        raise ServiceError("no active supervisor in the database")
    return {**row, "is_ai": False}


def _slot_schema(s) -> dict:
    if s.etype == "skill[]":
        return {"type": "array", "items": {"type": "object", "properties": {"skill": {"type": "string"},
                                                                         "level": {"type": "integer"}}}}
    if s.etype and s.etype.endswith("[]"):
        return {"type": "array", "items": {"type": "string"}, "description": "names"}
    if s.etype:
        return {"type": "string", "description": f"{s.etype} name or label" +
                ("; leave empty: the system chooses" if s.decidable else "")}
    spec = {k: v for k, v in s.spec.items() if k in ("type", "enum", "items", "description")}
    return spec or {"type": "string"}


def _action_tool(a: Action) -> dict:
    return {"name": f"act_{a.name}", "description": a.description + " (a proposal: checked, may wait for approval)",
            "inputSchema": {"type": "object", "properties": {s.name: _slot_schema(s) for s in a.slots},
                            "required": [s.name for s in a.slots if s.required and not s.decidable]}}


def tools(conn) -> list[dict]:
    out = [{"name": "ask", "description": "Send a message in plain language (any of pl/en/uk/ru) to the Łącznik "
                                          "assistant: questions are answered from live facts, requests become checked "
                                          "proposals.",
            "inputSchema": {"type": "object", "properties": {"message": {"type": "string"}}, "required": ["message"]}}]
    for tl in REGISTRY.values():
        if tl.kind == "read":
            out.append({"name": tl.name, "description": tl.description + " (read-only)",
                        "inputSchema": {"type": "object", "properties": tl.params, "required": list(tl.required)}})
    out += [_action_tool(a) for a in catalog(_actor(conn)).values()]
    return out


def call(conn, name: str, args: dict) -> tuple[str, bool]:
    actor = _actor(conn)
    if name == "ask":
        res = pipeline.run(conn, str(args.get("message") or ""), actor, lang=actor.get("ui_lang") or "pl",
                           source="mcp", session_id="mcp")
        return res["answer"], False
    if name in REGISTRY and REGISTRY[name].kind == "read":
        ctx = ToolContext(conn=conn, actor=actor, project_id=prj.default_project_id(conn), source="mcp")
        try:
            return compact(run_read(ctx, name, args)), False
        except (ServiceError, ValueError, TypeError, KeyError) as e:
            return str(e), True
    if name.startswith("act_"):
        action = name[4:]
        cat = catalog(actor)
        if action not in cat:
            return f"unknown action {action}", True
        intent = understand.validate({"kind": "act", "actions": [{"action": action, "args": args}]}, cat, "model",
                                     "mcp-client")
        res = pipeline.run(conn, f"[MCP] {action} {json.dumps(args, ensure_ascii=False)}", actor,
                           lang=actor.get("ui_lang") or "pl", source="mcp", session_id="mcp", intent=intent)
        return res["answer"], not res["proposals"]
    return f"unknown tool {name}", True


def handle(conn, msg: dict) -> dict | None:
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None:          # a notification (e.g. notifications/initialized): no answer
        return None
    try:
        if method == "initialize":
            result: Any = {"protocolVersion": params.get("protocolVersion") or PROTOCOL,
                           "capabilities": {"tools": {"listChanged": False}},
                           "serverInfo": {"name": "lacznik", "version": __version__}, "instructions": INSTRUCTIONS}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": tools(conn)}
        elif method == "tools/call":
            text, err = call(conn, params.get("name", ""), params.get("arguments") or {})
            result = {"content": [{"type": "text", "text": text}], "isError": err}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    except Exception as e:   # report, never crash the server
        log.exception("MCP call failed")
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)[:500]}}


def serve(stdin=None, stdout=None) -> None:
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    conn = db.connect()
    db.init_db(conn)
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            stdout.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}) + "\n")
            stdout.flush()
            continue
        out = handle(conn, msg)
        if out is not None:
            stdout.write(json.dumps(out, ensure_ascii=False, default=str) + "\n")
            stdout.flush()
