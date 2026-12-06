"""ACP (Agent Client Protocol) agent over stdio, for JetBrains Air and any ACP client.

    python -m v2 install-acp      writes ~/.jetbrains/acp.json (absolute .venv Python, repo on PYTHONPATH)
    python -m v2 acp              what the IDE starts

Same engine and database as the web portal: a message goes through ai/router.handle() (the model translates and picks
the goal; code resolves names and runs the recipe), as the supervisor named in LACZNIK_ACP_USER (name or id; default:
the first supervisor). The IDE shows:
- a plan: understand → code runs the recipe → answer;
- the router's decision as a tool call (goal, recipe, model);
- a permission request for a big change (Force / Cancel) and for a plan waiting in Approvals (Approve / Reject).
stdout carries only protocol messages; logs go to stderr.

Slash commands (no model needed): /status /approvals /autopilot /report /verify /offline on|off /lang pl|en|uk /help
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import sys
import uuid
from pathlib import Path
from typing import Any

from acp import PROTOCOL_VERSION, Agent, InitializeResponse, NewSessionResponse, PromptResponse, run_agent
from acp.schema import (AgentCapabilities, AgentMessageChunk, AgentPlanUpdate, ContentToolCallContent,
                        Implementation, PermissionOption, PlanEntry, PromptCapabilities, TextContentBlock,
                        ToolCallProgress, ToolCallStart, ToolCallUpdate)

from . import approvals, autopilot, db
from .ai import llm, router
from .tools import REGISTRY, ToolError, verify_log
from .tools.base import row

logging.basicConfig(stream=sys.stderr, level=os.environ.get("LACZNIK_LOG", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("lacznik.acp")

VERSION = "2.0"
LANGS = ("pl", "en", "uk")
HISTORY_TURNS = 8
HELP = {
    "pl": "Napisz polecenie lub pytanie (np. „kto jest najbardziej zmęczony?”, „zwolnij Martę”). Komendy: /status "
          "(sytuacja), /approvals (decyzje do podjęcia), /autopilot (jeden cykl), /report (PDF + CSV z podsumowaniem), "
          "/verify (łańcuch dziennika), "
          "/offline on|off (symulacja braku chmury), /lang pl|en|uk.",
    "en": "Write a command or a question (e.g. \"who is most tired?\", \"release Marta\"). Commands: /status, "
          "/approvals, /autopilot (one cycle), /report (PDF + CSV with a cited summary), /verify (log chain), "
          "/offline on|off (simulate a cloud outage), "
          "/lang pl|en|uk.",
    "uk": "Напишіть команду або питання. Команди: /status, /approvals, /autopilot, /report, /verify, /offline on|off, "
          "/lang pl|en|uk.",
}
LABELS = {
    "force": {"pl": "Wymuś", "en": "Force", "uk": "Примусово"},
    "cancel": {"pl": "Anuluj", "en": "Cancel", "uk": "Скасувати"},
    "approve": {"pl": "Zatwierdź", "en": "Approve", "uk": "Затвердити"},
    "reject": {"pl": "Odrzuć", "en": "Reject", "uk": "Відхилити"},
}


def _text(s: str) -> TextContentBlock:
    return TextContentBlock(type="text", text=s)


def _connect():
    return db.connect(db.DATA_DIR / "lacznik.db")


def ensure_database() -> None:
    """Empty database: load the demo (quietly: stdout belongs to the protocol)."""
    conn = _connect()
    try:
        if not conn.execute("SELECT COUNT(*) FROM people").fetchone()[0]:
            from . import seed
            seed.seed(conn)
            log.info("empty database: demo data loaded")
    finally:
        conn.close()


def operator(conn) -> dict:
    """The supervisor the IDE agent acts as: LACZNIK_ACP_USER (name or id), else the first active supervisor."""
    who = os.environ.get("LACZNIK_ACP_USER", "").strip()
    r = None
    if who:
        r = row(conn, "SELECT * FROM people WHERE (id = ? OR name = ?) AND active = 1 AND role = 'supervisor'",
                (int(who) if who.isdigit() else -1, who))
    r = r or row(conn, "SELECT * FROM people WHERE active = 1 AND role = 'supervisor' ORDER BY id LIMIT 1")
    if not r:
        raise ToolError("no active supervisor in the database")
    return dict(r)


def _lines(out: dict) -> list[str]:
    return [*out.get("done", []), *(f"⚠ {w}" for w in out.get("warnings", [])),
            *(f"→ {s}" for s in out.get("suggestions", []))] or ["OK"]


class LacznikAgent(Agent):
    def __init__(self) -> None:
        self.client: Any = None
        self.sessions: dict[str, dict] = {}

    def on_connect(self, conn: Any) -> None:
        self.client = conn

    # ------------------------------------------------------------ protocol
    async def initialize(self, protocol_version: int, client_capabilities: Any = None, client_info: Any = None,
                         **kwargs: Any) -> InitializeResponse:
        return InitializeResponse(
            protocol_version=min(int(protocol_version or PROTOCOL_VERSION), PROTOCOL_VERSION),
            agent_capabilities=AgentCapabilities(load_session=False, prompt_capabilities=PromptCapabilities(
                image=False, audio=False, embedded_context=True)),
            agent_info=Implementation(name="lacznik", title="Łącznik — crisis coordination", version=VERSION),
            auth_methods=[])

    async def authenticate(self, method_id: str, **kwargs: Any) -> None:
        return None

    async def new_session(self, cwd: str, mcp_servers: Any = None, **kwargs: Any) -> NewSessionResponse:
        sid = uuid.uuid4().hex
        self.sessions[sid] = self._session()
        return NewSessionResponse(session_id=sid)

    def _session(self) -> dict:
        lang = os.environ.get("LACZNIK_ACP_LANG", "pl")
        return {"lang": lang if lang in LANGS else "pl", "history": [], "cancelled": False}

    async def cancel(self, session_id: str, **kwargs: Any) -> None:
        if session_id in self.sessions:
            self.sessions[session_id]["cancelled"] = True

    async def prompt(self, session_id: str, prompt: list[Any], **kwargs: Any) -> PromptResponse:
        sess = self.sessions.setdefault(session_id, self._session())
        sess["cancelled"] = False
        text = self._prompt_text(prompt).strip()
        try:
            if text.startswith("/"):
                await self._command(session_id, sess, text)
            elif text:
                await self._run(session_id, sess, text)
        except Exception as e:  # report instead of breaking the IDE session
            log.exception("prompt failed")
            await self._say(session_id, f"⚠ {e.__class__.__name__}: {e}")
        return PromptResponse(stop_reason="cancelled" if sess["cancelled"] else "end_turn")

    # ------------------------------------------------------------ helpers
    @staticmethod
    def _prompt_text(blocks: list[Any]) -> str:
        parts = []
        for b in blocks:
            if getattr(b, "type", None) == "text":
                parts.append(b.text)
            elif getattr(b, "type", None) == "resource" and getattr(getattr(b, "resource", None), "text", None):
                parts.append(b.resource.text)
        return "\n".join(parts)

    async def _say(self, sid: str, text: str) -> None:
        await self.client.session_update(session_id=sid, update=AgentMessageChunk(
            session_update="agent_message_chunk", content=_text(text)))

    async def _plan(self, sid: str, steps: list[list[str]]) -> None:
        await self.client.session_update(session_id=sid, update=AgentPlanUpdate(
            session_update="plan", entries=[PlanEntry(content=c, priority="high", status=s) for c, s in steps]))

    async def _tool(self, sid: str, call_id: str, title: str, kind: str, text: str, ok: bool = True,
                    raw: Any = None) -> None:
        await self.client.session_update(session_id=sid, update=ToolCallStart(
            session_update="tool_call", tool_call_id=call_id, title=title, kind=kind, status="in_progress",
            raw_input=raw))
        await self.client.session_update(session_id=sid, update=ToolCallProgress(
            session_update="tool_call_update", tool_call_id=call_id, status="completed" if ok else "failed",
            content=[ContentToolCallContent(type="content", content=_text(text))]))

    async def _in_thread(self, fn: Any, *args: Any) -> Any:
        def work() -> Any:
            conn = _connect()
            try:
                return fn(conn, *args)
            finally:
                conn.close()
        return await asyncio.get_running_loop().run_in_executor(None, work)

    async def _choose(self, sid: str, call_id: str, title: str, details: str, yes: str, no: str, lang: str) -> bool:
        resp = await self.client.request_permission(
            session_id=sid,
            tool_call=ToolCallUpdate(tool_call_id=call_id, title=title, kind="edit", status="pending",
                                     content=[ContentToolCallContent(type="content", content=_text(details))]),
            options=[PermissionOption(option_id=yes, name=LABELS[yes][lang], kind="allow_once"),
                     PermissionOption(option_id=no, name=LABELS[no][lang], kind="reject_once")])
        return getattr(resp.outcome, "option_id", None) == yes

    # ------------------------------------------------------------ main flow
    async def _run(self, sid: str, sess: dict, text: str) -> None:
        steps = [["Understand (language model)", "in_progress"], ["Code resolves names, runs the recipe", "pending"],
                 ["Answer", "pending"]]
        await self._plan(sid, steps)
        history = sess["history"][-HISTORY_TURNS:]
        res = await self._in_thread(lambda c: router.handle(c, operator(c), text, sess["lang"], history=history))
        if res.get("lang") in LANGS:
            sess["lang"] = res["lang"]
        kind = res.get("kind", "")
        steps[0] = [f"Understood: {kind}" + (f" → {res['recipe']}" if res.get("recipe") else ""), "completed"]
        steps[1][1] = "completed"
        await self._plan(sid, steps)
        meta = " · ".join(x for x in (kind, res.get("model") or "", f"“{res['english']}”" if res.get("english") else "")
                          if x)
        await self._tool(sid, f"route-{uuid.uuid4().hex[:8]}", f"router: {kind}", "think", meta or kind,
                         ok=kind not in ("error", "no_model"),
                         raw={"recipe": res.get("recipe"), "args": res.get("args")})
        lines = [str(x) for x in res.get("lines") or []]
        await self._say(sid, "\n".join(lines) or "—")
        if kind == "no_model" and res.get("reason"):
            await self._say(sid, f"\n({res['reason']})")
        sess["history"].append({"text": text, "lines": lines})
        if sess["cancelled"]:
            return
        if kind == "confirm" and res.get("recipe") in REGISTRY:
            await self._force(sid, sess, res)
        elif kind == "plan_queued" and res.get("approval_id"):
            await self._decide(sid, sess, int(res["approval_id"]))
        steps[2][1] = "completed"
        await self._plan(sid, steps)

    async def _force(self, sid: str, sess: dict, res: dict) -> None:
        """A big change the tree refused without force: the supervisor in the IDE decides."""
        lang, name, args = sess["lang"], res["recipe"], dict(res.get("args") or {})
        details = "\n".join(res.get("lines") or []) + f"\n\n{name} {json.dumps(args, ensure_ascii=False)}"
        if not await self._choose(sid, f"force-{uuid.uuid4().hex[:8]}", f"⚠ {name.replace('_', ' ')}", details,
                                  "force", "cancel", lang):
            await self._say(sid, "\n✖ " + LABELS["cancel"][lang])
            return
        if "force" in inspect.signature(REGISTRY[name].fn).parameters:
            args["force"] = True

        def run(c):
            try:
                return _lines(router.execute(c, operator(c), name, args))
            except ToolError as e:
                return [f"⚠ {e}"]
        out = await self._in_thread(run)
        out = await self._in_thread(lambda c: router.translate(c, out, lang))
        await self._say(sid, "\n" + "\n".join(out))

    async def _decide(self, sid: str, sess: dict, approval_id: int) -> None:
        lang = sess["lang"]
        a = await self._in_thread(lambda c: row(c, "SELECT * FROM approvals WHERE id = ?", (approval_id,)))
        if not a or a["status"] != "pending":
            return
        details = f"{a['summary']}\nrisk: {a['risk'] or '-'} · kind: {a['kind']}"
        if a["args"]:
            details += f"\n{a['args'][:1500]}"
        approve = await self._choose(sid, f"approval-{approval_id}", f"#{approval_id} {a['summary']}", details,
                                     "approve", "reject", lang)

        def run(c):
            try:
                return approvals.decide(c, operator(c), approval_id, approve)
            except ToolError as e:
                return {"status": "failed", "error": str(e)}
        out = await self._in_thread(run)
        mark = {"approved": "✅", "rejected": "✖"}.get(out["status"], "⚠")
        tail = out.get("error") or "; ".join(map(str, out.get("done", [])))
        await self._say(sid, f"\n{mark} #{approval_id}: {out['status']}" + (f" — {tail}" if tail else ""))

    async def _command(self, sid: str, sess: dict, text: str) -> None:
        cmd, _, arg = text.partition(" ")
        cmd, arg, lang = cmd.lower(), arg.strip().lower(), sess["lang"]
        if cmd == "/status":
            await self._say(sid, await self._in_thread(lambda c: router.state(c, operator(c))))
        elif cmd == "/approvals":
            ids = await self._in_thread(lambda c: [a["id"] for a in approvals.pending(c)])
            await self._say(sid, f"{len(ids)} " + ("czeka na decyzję" if lang == "pl" else "waiting"))
            for aid in ids:
                if sess["cancelled"]:
                    break
                await self._decide(sid, sess, aid)
        elif cmd == "/autopilot":
            steps = await self._in_thread(autopilot.run_cycle)
            await self._tool(sid, "autopilot", "autopilot cycle", "think", f"{len(steps)} step(s)")
            await self._say(sid, "\n".join(map(str, steps)) or "—")
        elif cmd == "/report":
            def make(c):
                from . import reports
                iid = c.execute("SELECT id FROM incidents WHERE status = 'active' ORDER BY id DESC LIMIT 1").fetchone()
                if not iid:
                    return "no active project"
                d, summ = reports.build(c, iid[0], lang)
                out = db.DATA_DIR / "reports"
                out.mkdir(parents=True, exist_ok=True)
                stem = out / f"raport-{iid[0]}-{d['generated_at'][:16].replace(':', '').replace('-', '')}"
                stem.with_suffix(".pdf").write_bytes(reports.pdf(d, summ, lang))
                Path(f"{stem}-csv.zip").write_bytes(reports.csv_zip(d, summ))
                how = f"model {summ['model']}" if summ["method"] == "model" else "code (no model)"
                return (f"{d['incident']['name']} — summary by {how}:\n" + "\n".join(f"• {x}" for x in reports.summary_lines(summ))
                        + f"\n\nPDF: {stem.with_suffix('.pdf')}\nCSV: {stem}-csv.zip")
            await self._tool(sid, "report", "report: cited summary + PDF + CSV", "think", "ok")
            await self._say(sid, await self._in_thread(make))
        elif cmd == "/verify":
            r = await self._in_thread(verify_log)
            await self._say(sid, f"log chain intact ({r['checked']} entries)" if r["ok"] else
                            f"LOG CHAIN BROKEN at entry #{r['first_bad_id']}")
        elif cmd == "/offline":
            on = arg in ("on", "1", "true", "tak")
            await self._in_thread(lambda c: db.set_rule(c, "cloud_off", "1" if on else "0"))
            llm.set_force_offline(on)
            await self._say(sid, "AI: " + ("cloud cut off: local model (Ollama) if running, otherwise forms" if on
                                           else "cloud restored"))
        elif cmd == "/lang" and arg in LANGS:
            sess["lang"] = arg
            await self._say(sid, f"Language: {arg}")
        else:
            await self._say(sid, HELP.get(lang, HELP["en"]))


# ---------------------------------------------------------------- IDE registration
def install(user: str | None = None, path: str | None = None, python: str | None = None) -> str:
    """Add "Lacznik" to ~/.jetbrains/acp.json (other agents in the file are kept)."""
    target = Path(path).expanduser() if path else Path.home() / ".jetbrains" / "acp.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    data: dict = {}
    note = ""
    if target.exists():
        try:
            data = json.loads(target.read_text(encoding="utf-8")) or {}
        except json.JSONDecodeError:
            backup = target.with_suffix(".json.bak")
            backup.write_text(target.read_text(encoding="utf-8"), encoding="utf-8")
            note = f"(the old file was not valid JSON; a copy is in {backup})\n"
            data = {}
    root = Path(__file__).resolve().parent.parent
    env = {"PYTHONPATH": str(root), "PYTHONIOENCODING": "utf-8",
           "LACZNIK_V2_DATA_DIR": str(Path(db.DATA_DIR).resolve())}
    if user:
        env["LACZNIK_ACP_USER"] = user
    data.setdefault("agent_servers", {})["Lacznik"] = {
        "command": python or sys.executable, "args": ["-m", "v2", "acp"], "env": env}
    target.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return (f"{note}Wrote {target}\n  command: {python or sys.executable} -m v2 acp\n"
            "Restart the JetBrains IDE, open the AI chat (Air) and pick the agent \"Lacznik\". Keys come from the "
            f"repository's .env ({root / '.env'}).")


def main() -> None:
    ensure_database()
    log.info("Łącznik v2 ACP agent starting (db %s)", db.DATA_DIR / "lacznik.db")
    asyncio.run(run_agent(LacznikAgent()))


if __name__ == "__main__":
    from . import config
    config.load_env()
    main()
