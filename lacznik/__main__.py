"""Command line: python -m lacznik <command>

  setup            create the database, load PSP shelters (offline snapshot) and demo data
  reset            delete the database and run setup again (fresh demo, times relative to now)
  serve            start the web app (phones on the same network can join)
  acp              run the ACP agent over stdio (this is what JetBrains Air starts)
  install-acp      add this agent to ~/.jetbrains/acp.json
  doctor           check configured AI models (one tiny request each)
  shelters fetch   download the official PSP CSV (needs Internet) and import it
  shelters info    show how many shelter points are loaded and from where
  backup           make a timestamped copy of the database
  verify           verify the log hash chain
  tamper <id>      DEMO ONLY: overwrite one log entry to show that `verify` detects it
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sys
from pathlib import Path

from . import config, db, logbook


def _lan_ips() -> list[str]:
    ips: set[str] = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))  # no packet is sent; picks the outgoing interface
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith("127."))


def cmd_setup(_: argparse.Namespace) -> None:
    from . import seed
    from .services import shelters

    conn = db.connect()
    db.init_db(conn)
    shelters.ensure_loaded(conn)
    print(f"Shelters: {shelters.info(conn)}")
    if db.scalar(conn, "SELECT COUNT(*) FROM people"):
        print("Database already has data. Use `python -m lacznik reset` for a fresh demo.")
        return
    result = seed.seed(conn)
    print(f"Demo data ready: project #{result['project_id']}, {result['people']} people, "
          f"log chain {'OK' if result['chain']['ok'] else 'BROKEN'} ({result['chain']['checked']} entries).")
    print(f"Database: {config.DB_PATH}")
    print("All demo accounts use PIN 1234.")


def cmd_reset(args: argparse.Namespace) -> None:
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(config.DB_PATH) + suffix)
        if p.exists():
            p.unlink()
    cmd_setup(args)


def cmd_serve(args: argparse.Namespace) -> None:
    import uvicorn

    port = args.port or config.PORT
    print("Łącznik web app")
    print(f"  this computer:  http://127.0.0.1:{port}")
    for ip in _lan_ips():
        print(f"  phones (same Wi-Fi/LAN):  http://{ip}:{port}")
    uvicorn.run("lacznik.web.app:app", host=args.host or config.HOST, port=port, log_level="info")


def cmd_acp(_: argparse.Namespace) -> None:
    from .acp_agent import main

    main()


def cmd_mcp(_: argparse.Namespace) -> None:
    """MCP server on stdio: the same actions for any MCP client (logs go to stderr, never stdout)."""
    import logging

    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    from .mcp_server import serve

    serve()


def cmd_install_acp(args: argparse.Namespace) -> None:
    target = Path(args.path).expanduser() if args.path else Path.home() / ".jetbrains" / "acp.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    data = {}
    if target.exists():
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            backup = target.with_suffix(".json.bak")
            backup.write_text(target.read_text(encoding="utf-8"), encoding="utf-8")
            print(f"Existing {target} was not valid JSON; saved a copy to {backup}")
        data.setdefault("agent_servers", {})
    if args.docker:
        # agent runs inside the running web container: same filesystem, database and .env.
        # -i pipes the IDE's stdin in; no -t (a TTY would turn "\n" into "\r\n" and break JSON-RPC)
        docker = shutil.which("docker")
        if not docker:
            raise SystemExit("docker not found in PATH")
        data["agent_servers"]["Lacznik"] = {
            "command": docker,
            "args": ["exec", "-i", args.docker, "python3", "-m", "lacznik", "acp"],
        }
    else:
        data["agent_servers"]["Lacznik"] = {
            "command": sys.executable,
            "args": ["-m", "lacznik", "acp"],
            "env": {"PYTHONPATH": str(config.REPO_DIR), "LACZNIK_DB": str(config.DB_PATH.resolve()),
                    "PYTHONIOENCODING": "utf-8"},
        }
    target.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote {target}")
    print("Restart the JetBrains IDE, open the Air tool window and pick the agent “Lacznik”.")


def cmd_doctor(_: argparse.Namespace) -> None:
    from .ai import llm

    print(json.dumps(llm.doctor(), indent=2, ensure_ascii=False))


def cmd_shelters(args: argparse.Namespace) -> None:
    from .services import shelters

    conn = db.connect()
    db.init_db(conn)
    if args.action == "fetch":
        print(shelters.fetch_official(conn))
    elif args.action == "import":
        print(shelters.import_file(conn, Path(args.file)))
    else:
        print(shelters.info(conn))


def cmd_backup(_: argparse.Namespace) -> None:
    print(db.backup(db.connect(), "manual"))


def cmd_verify(_: argparse.Namespace) -> None:
    print(logbook.verify_chain(db.connect()))


def cmd_tamper(args: argparse.Namespace) -> None:
    conn = db.connect()
    conn.execute("UPDATE log SET text = text || ' [EDITED]' WHERE id = ?", (args.id,))
    print(f"Entry #{args.id} edited (demo). {logbook.verify_chain(conn)}")
    print("Run `python -m lacznik reset` to restore the demo.")


def cmd_tools_doc(_: argparse.Namespace) -> None:
    from .ai import tools_doc
    print(f"written {tools_doc.write()}")


def main(argv: list[str] | None = None) -> None:
    if sys.platform == "win32":
        os.environ.setdefault("PYTHONIOENCODING", "utf-8")
        try:
            sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(prog="python -m lacznik", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup").set_defaults(fn=cmd_setup)
    sub.add_parser("reset").set_defaults(fn=cmd_reset)
    sp = sub.add_parser("serve")
    sp.add_argument("--host")
    sp.add_argument("--port", type=int)
    sp.set_defaults(fn=cmd_serve)
    sub.add_parser("acp").set_defaults(fn=cmd_acp)
    sub.add_parser("mcp").set_defaults(fn=cmd_mcp)
    ia = sub.add_parser("install-acp")
    ia.add_argument("--path", help="acp.json location (default ~/.jetbrains/acp.json)")
    ia.add_argument("--docker", metavar="CONTAINER",
                    help="run the agent with `docker exec -i CONTAINER` (shares the web container's database)")
    ia.set_defaults(fn=cmd_install_acp)
    sub.add_parser("doctor").set_defaults(fn=cmd_doctor)
    sh = sub.add_parser("shelters")
    sh.add_argument("action", choices=["fetch", "import", "info"])
    sh.add_argument("file", nargs="?")
    sh.set_defaults(fn=cmd_shelters)
    sub.add_parser("backup").set_defaults(fn=cmd_backup)
    sub.add_parser("verify").set_defaults(fn=cmd_verify)
    sub.add_parser("tools-doc").set_defaults(fn=cmd_tools_doc)
    tp = sub.add_parser("tamper")
    tp.add_argument("id", type=int)
    tp.set_defaults(fn=cmd_tamper)
    args = p.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
