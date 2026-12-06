"""Łącznik v2 command line. Run from the repository root:

    python -m v2 serve [--host H] [--port P] [--no-autopilot]   portal + autopilot (first start loads the demo)
    python -m v2 seed                                           wipe the database, load the demo relative to now
    python -m v2 reset                                          same as seed
    python -m v2 doctor                                         which models / speech engines answer; .env files read
    python -m v2 verify                                         check the log's hash chain
    python -m v2 mcp                                            MCP server on stdio
    python -m v2 acp                                            ACP agent on stdio (JetBrains Air)
    python -m v2 install-acp                                    register the ACP agent in ~/.jetbrains/acp.json

Every command reads the repository's .env first (v2/config.py); variables already set in the shell win.
"""
from __future__ import annotations

import argparse
import os
import socket
import sys

from . import config


def _lan_ip() -> str | None:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("10.255.255.255", 1))           # no packet is sent; picks the outgoing interface
            ip = s.getsockname()[0]
        finally:
            s.close()
        return None if ip.startswith("127.") else ip
    except OSError:
        return None


def cmd_serve(a: argparse.Namespace) -> int:
    import uvicorn

    from . import db
    path = db.DATA_DIR / "lacznik.db"
    if not path.exists() and os.environ.get("LACZNIK_V2_SEED", "1") != "0":
        from . import seed
        seed.main()                                    # first start: demo data (LACZNIK_V2_SEED=0 starts empty)
    from .web.app import create_app
    host = a.host or os.environ.get("LACZNIK_HOST", "127.0.0.1")
    port = a.port or int(os.environ.get("LACZNIK_V2_PORT", "8090"))
    print(f"Łącznik v2 → http://127.0.0.1:{port}", flush=True)
    if host in ("0.0.0.0", "::") and (ip := _lan_ip()):
        print(f"           phones on the same Wi-Fi → http://{ip}:{port}", flush=True)
    print(f"           .env read: {', '.join(config.loaded) or 'none (keys must be in the shell)'}", flush=True)
    uvicorn.run(create_app(run_autopilot=False if a.no_autopilot else None), host=host, port=port)
    return 0


def cmd_seed(a: argparse.Namespace) -> int:
    from . import seed
    seed.main()
    return 0


def _probe_url(url: str) -> str:
    import httpx
    try:
        with httpx.Client(timeout=2.0) as c:
            r = c.get(url)
        return f"reachable (HTTP {r.status_code})"
    except httpx.HTTPError as e:
        return f"not reachable ({type(e).__name__})"


def cmd_doctor(a: argparse.Namespace) -> int:
    from .ai import llm, speech
    print("Łącznik v2 doctor")
    print(f"  .env files read : {', '.join(config.loaded) or 'none'}")
    stale = config.v1_only_set()
    if stale:
        print(f"  v1-only names (ignored by v2, safe to delete): {', '.join(stale)}")
    for k in ("ZAI_API_KEY", "OPENROUTER_API_KEY"):
        print(f"  {k:<19}: {'set' if os.environ.get(k) else 'NOT SET'}")
    print()
    report = llm.doctor()
    main_ok = False
    for role, entries in report.items():
        print(f"  [{role}]")
        for e in entries:
            tag = f" ({e['fallback']})" if e.get("fallback") else ""
            lat = f", {e['latency_ms']} ms" if e.get("latency_ms") else ""
            print(f"    {e['model']}{tag}: {e['result']}{lat}")
            if role == "main" and e.get("result") == "ok":
                main_ok = True
    print()
    print("  [real chat request: the router prompt, each main model]")
    try:
        from . import db
        from .ai import router
        conn = db.connect(db.DATA_DIR / "lacznik.db")
        sup = conn.execute("SELECT * FROM people WHERE role = 'supervisor' AND active = 1 ORDER BY id LIMIT 1").fetchone()
        if sup:
            for r in router.selftest(conn, dict(sup)):
                lat = f", {r['latency_ms']} ms" if r.get("latency_ms") else ""
                print(f"    {r['model']}: {r['result']}{lat}  (prompt ≈ {r['prompt_tokens_est']} tokens)")
                if r["model"].startswith("ollama:") and not r["result"].startswith("ok"):
                    print("      → a local model may need a longer context: OLLAMA_CONTEXT_LENGTH=16384 (see README)")
    except Exception as e:  # never let the check itself break doctor
        print(f"    could not run: {e}")
    print()
    print("  [speech]")
    for tier, label, _fn in speech.engines(cloud_off=False):
        extra = f" → {_probe_url(label.split(' ', 1)[1])}" if label.startswith("whisper.cpp ") else ""
        print(f"    {tier}: {label}{extra}")
    print()
    print("  verdict:", "the assistant can answer" if main_ok else
          "NO main model answered: the assistant will say 'no model' (check keys / network / Ollama)")
    return 0 if main_ok else 1


def cmd_verify(a: argparse.Namespace) -> int:
    from . import db
    from .tools import verify_log
    conn = db.connect(db.DATA_DIR / "lacznik.db")
    r = verify_log(conn)
    print(f"log chain intact, {r['checked']} entries" if r["ok"] else
          f"LOG CHAIN BROKEN at entry #{r['first_bad_id']} (after {r['checked']} good entries)")
    return 0 if r["ok"] else 2


def cmd_mcp(a: argparse.Namespace) -> int:
    from .mcp_server import serve
    serve()
    return 0


def cmd_acp(a: argparse.Namespace) -> int:
    from .acp_agent import main
    main()
    return 0


def cmd_install_acp(a: argparse.Namespace) -> int:
    from .acp_agent import install
    print(install(user=a.user, path=a.path))
    return 0


def main(argv: list[str] | None = None) -> int:
    config.load_env()
    ap = argparse.ArgumentParser(prog="python -m v2", description="Łącznik v2")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="web portal + autopilot")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    s.add_argument("--no-autopilot", action="store_true")
    s.set_defaults(fn=cmd_serve)
    sub.add_parser("seed", help="wipe the database and load the demo").set_defaults(fn=cmd_seed)
    sub.add_parser("reset", help="same as seed").set_defaults(fn=cmd_seed)
    sub.add_parser("doctor", help="check models and speech").set_defaults(fn=cmd_doctor)
    sub.add_parser("verify", help="check the log's hash chain").set_defaults(fn=cmd_verify)
    sub.add_parser("mcp", help="MCP server on stdio").set_defaults(fn=cmd_mcp)
    sub.add_parser("acp", help="ACP agent on stdio (JetBrains Air)").set_defaults(fn=cmd_acp)
    i = sub.add_parser("install-acp", help="register the ACP agent in ~/.jetbrains/acp.json")
    i.add_argument("--user", help="person the IDE agent acts as (default: first supervisor)")
    i.add_argument("--path", help="acp.json location (default: ~/.jetbrains/acp.json)")
    i.set_defaults(fn=cmd_install_acp)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
