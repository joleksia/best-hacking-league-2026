"""MCP server (Model Context Protocol, stdio): Łącznik v2's tools for any MCP client.

    make mcp   (= python -m v2 mcp)   # Claude Desktop, JetBrains AI Assistant, any MCP host

Tools offered:
  ask            a message in plain language -> the same router as the web assistant (TREE 2)
  state          the current situation as text (read-only)
  <recipe>       every recipe, with names instead of ids (people, tasks, projects, items, places)
  <atomic tool>  every atomic tool, same rules (their descriptions name the recipe to prefer)

The client's model gets no shortcut: names go through the same resolution, every tool checks its own preconditions,
big changes come back as a warning until the client repeats the call with "force": true, and every change lands in
the hash-chained log. The server acts as the supervisor named in LACZNIK_MCP_USER (id or full name; default: the first
active supervisor). JSON-RPC 2.0, one message per line; no SDK needed.
"""
from __future__ import annotations

import inspect
import json
import os
import sys
import typing
from typing import Any

from . import db
from .ai import router
from .recipes import BigChange
from .tools import REGISTRY, ToolError
from .tools.base import row

PROTOCOL = "2025-06-18"
INSTRUCTIONS = ("Łącznik coordinates volunteers, tasks and supplies in a crisis. Prefer recipes (release, replace, "
                "assign_to_task, open_incident, ...) over atomic tools: they run the mandatory steps in order. Use NAMES "
                "for people, tasks, projects, items and places, never ids. A big change answers with a warning and a "
                "safer option; repeat with force=true only if the supervisor confirmed. Use `ask` for plain language "
                "and `state` for facts.")


def _actor(conn) -> dict:
    name = os.environ.get("LACZNIK_MCP_USER", "").strip()
    r = None
    if name:
        r = row(conn, "SELECT * FROM people WHERE (id = ? OR name = ?) AND active = 1 AND role = 'supervisor'",
                (int(name) if name.isdigit() else -1, name))
    r = r or row(conn, "SELECT * FROM people WHERE active = 1 AND role = 'supervisor' ORDER BY id LIMIT 1")
    if not r:
        raise ToolError("no active supervisor in the database")
    return r


def _schema(fn) -> dict:
    hints = typing.get_type_hints(fn)
    props, required = {}, []
    for name, p in list(inspect.signature(fn).parameters.items())[2:]:
        t = str(hints.get(name, ""))
        if name == "person_ids":
            s = {"type": "array", "items": {"type": "string"}, "description": "people's names"}
        elif name in router.PERSON_ARGS or name.endswith("_id"):
            s = {"type": "string", "description": f"name ({name.removesuffix('_id')})"}
        elif "bool" in t:
            s = {"type": "boolean"}
        elif "int" in t and "dict" not in t and "list" not in t:
            s = {"type": "integer"}
        elif "float" in t:
            s = {"type": "number"}
        elif "dict" in t:
            s = {"type": "object"}
        elif "list" in t:
            s = {"type": "array", "items": {"type": "object" if "dict" in t else "string"}}
        else:
            s = {"type": "string"}
        props[name] = s
        if p.default is inspect.Parameter.empty:
            required.append(name)
    return {"type": "object", "properties": props, "required": required}


def tools() -> list[dict]:
    out = [{"name": "ask", "description": "A message in plain language (any language): the assistant picks and runs the "
                                         "right recipe, answers a question, or asks back.",
            "inputSchema": {"type": "object", "properties": {"message": {"type": "string"}}, "required": ["message"]}},
           {"name": "state", "description": "The current situation: projects, tasks, people and fatigue, stock, alerts.",
            "inputSchema": {"type": "object", "properties": {}}}]
    for kind in ("recipe", "atomic"):
        for t in REGISTRY.values():
            if (t.kind == "recipe") == (kind == "recipe") and t.kind != "read":
                out.append({"name": t.name, "description": (("[recipe] " if kind == "recipe" else "") + t.doc)[:1500],
                            "inputSchema": _schema(t.fn)})
    return out


def call(conn, name: str, args: dict) -> tuple[str, bool]:
    actor = _actor(conn)
    if name == "ask":
        res = router.handle(conn, actor, str(args.get("message") or ""), "en")
        return "\n".join(res.get("lines") or [res.get("kind", "")]), res.get("kind") in ("error", "no_model")
    if name == "state":
        return router.state(conn, actor), False
    if name not in REGISTRY or REGISTRY[name].kind == "read":
        return f"unknown tool {name}", True
    force = bool(args.pop("force", False))
    try:
        resolved = router.resolve(conn, name, args)
        if force and "force" in inspect.signature(REGISTRY[name].fn).parameters:
            resolved["force"] = True
        out = router.execute(conn, actor, name, resolved)
    except router.Unclear as e:
        return str(e), True
    except BigChange as e:
        return f"BIG CHANGE, nothing done: {e} Repeat with force=true only if the supervisor confirmed.", True
    except ToolError as e:
        return str(e), True
    lines = out.get("done", []) + [f"warning: {w}" for w in out.get("warnings", [])] + \
        [f"suggestion: {s}" for s in out.get("suggestions", [])]
    return "\n".join(lines) or "OK", False


def handle(conn, msg: dict) -> dict | None:
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None:          # a notification (e.g. notifications/initialized): no answer
        return None
    try:
        if method == "initialize":
            result: Any = {"protocolVersion": params.get("protocolVersion") or PROTOCOL,
                           "capabilities": {"tools": {"listChanged": False}},
                           "serverInfo": {"name": "lacznik-v2", "version": "2.0"}, "instructions": INSTRUCTIONS}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": tools()}
        elif method == "tools/call":
            text, err = call(conn, params.get("name", ""), dict(params.get("arguments") or {}))
            result = {"content": [{"type": "text", "text": text}], "isError": err}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    except Exception as e:   # report, never crash the server
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)[:500]}}


def serve(stdin=None, stdout=None, path=None) -> None:
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    conn = db.connect(path)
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


if __name__ == "__main__":
    from . import config
    config.load_env()
    serve()
