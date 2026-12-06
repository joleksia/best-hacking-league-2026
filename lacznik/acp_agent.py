"""ACP (Agent Client Protocol) agent over stdio, for JetBrains Air.

The IDE starts `python -m lacznik acp` (see `python -m lacznik install-acp`). The agent uses
the same orchestrator, tools, guard, verifiers and database as the web app, and:
- streams the pipeline as an ACP plan (understand -> resolve + decide -> verification -> policy),
- shows every tool call (read tools, proposals) as ACP tool calls,
- asks the operator with session/request_permission for every proposal that waits for a
  human, showing the summary, the verifiers' verdicts and the guard result.
stdout carries only protocol messages; logs go to stderr.

Slash commands (work without any model): /status /approvals /autopilot /report /verify
/offline on|off /lang pl|en|uk|ru /help
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import uuid
from typing import Any

from acp import PROTOCOL_VERSION, Agent, InitializeResponse, NewSessionResponse, PromptResponse, run_agent
from acp.schema import (AgentCapabilities, AgentMessageChunk, AgentPlanUpdate, ContentToolCallContent,
                        Implementation, PermissionOption, PlanEntry, PromptCapabilities, TextContentBlock,
                        ToolCallProgress, ToolCallStart, ToolCallUpdate)

from . import __version__, config, db, logbook
from .ai import autopilot, llm, pipeline, proposals, reporter, rules
from .i18n import t
from .services import people as ppl
from .services import projects as prj
from .services import reports as rep

logging.basicConfig(stream=sys.stderr, level=os.environ.get("LACZNIK_LOG", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("lacznik.acp")

HELP = {
    "pl": "Komendy: /status (sytuacja), /approvals (decyzje do podjęcia), /autopilot (uruchom cykl), "
          "/report (PDF+CSV), /verify (łańcuch dziennika), /offline on|off (symulacja braku chmury), "
          "/lang pl|en|uk|ru. Albo po prostu napisz, czego potrzebujesz.",
    "en": "Commands: /status, /approvals, /autopilot, /report (PDF+CSV), /verify (log chain), /offline on|off "
          "(simulate cloud outage), /lang pl|en|uk|ru. Or just write what you need.",
    "uk": "Команди: /status, /approvals, /autopilot, /report (PDF+CSV), /verify, /offline on|off, /lang pl|en|uk|ru. "
          "Або просто напишіть, що потрібно.",
    "ru": "Команды: /status, /approvals, /autopilot, /report (PDF+CSV), /verify, /offline on|off, /lang pl|en|uk|ru. "
          "Или просто напишите, что нужно.",
}

TOOL_KIND = {"read": "read", "write": "edit"}


def _text(s: str) -> TextContentBlock:
    return TextContentBlock(type="text", text=s)


def ensure_database() -> None:
    conn = db.connect()
    db.init_db(conn)
    if not db.scalar(conn, "SELECT COUNT(*) FROM people"):
        from . import seed
        log.info("empty database, creating demo data")
        seed.seed(conn)
    conn.close()


def operator() -> dict:
    conn = db.connect()
    pid = (os.environ.get("LACZNIK_ACP_USER") or "").strip()      # a person id or a full name
    person = ppl.get_person(conn, int(pid)) if pid.isdigit() else \
        (db.row(conn, "SELECT * FROM people WHERE full_name = ? AND active = 1", (pid,)) if pid else None)
    if not person:
        person = db.row(conn, "SELECT * FROM people WHERE role = 'supervisor' AND active = 1 ORDER BY id LIMIT 1")
    conn.close()
    return {**person, "is_ai": False}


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
            agent_info=Implementation(name="lacznik", title="Łącznik — crisis coordination", version=__version__),
            auth_methods=[])

    async def authenticate(self, method_id: str, **kwargs: Any) -> None:
        return None

    async def new_session(self, cwd: str, mcp_servers: Any = None, **kwargs: Any) -> NewSessionResponse:
        sid = uuid.uuid4().hex
        actor = operator()
        lang = os.environ.get("LACZNIK_ACP_LANG") or actor.get("ui_lang") or config.DEFAULT_LANG
        self.sessions[sid] = {"actor": actor, "lang": lang if lang in config.LANGS else "pl", "cancelled": False}
        return NewSessionResponse(session_id=sid)

    async def cancel(self, session_id: str, **kwargs: Any) -> None:
        if session_id in self.sessions:
            self.sessions[session_id]["cancelled"] = True

    async def prompt(self, session_id: str, prompt: list[Any], **kwargs: Any) -> PromptResponse:
        sess = self.sessions.setdefault(session_id, {"actor": operator(), "lang": "pl", "cancelled": False})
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

    async def _plan(self, sid: str, steps: list[tuple[str, str]]) -> None:
        await self.client.session_update(session_id=sid, update=AgentPlanUpdate(
            session_update="plan", entries=[PlanEntry(content=c, priority="high", status=s) for c, s in steps]))

    async def _tool_start(self, sid: str, call_id: str, title: str, kind: str, raw: Any = None) -> None:
        await self.client.session_update(session_id=sid, update=ToolCallStart(
            session_update="tool_call", tool_call_id=call_id, title=title, kind=kind, status="in_progress",
            raw_input=raw))

    async def _tool_done(self, sid: str, call_id: str, text: str, ok: bool = True) -> None:
        await self.client.session_update(session_id=sid, update=ToolCallProgress(
            session_update="tool_call_update", tool_call_id=call_id, status="completed" if ok else "failed",
            content=[ContentToolCallContent(type="content", content=_text(text))]))

    async def _in_thread(self, fn: Any, *args: Any) -> Any:
        def work() -> Any:
            conn = db.connect()
            try:
                return fn(conn, *args)
            finally:
                conn.close()
        return await asyncio.get_running_loop().run_in_executor(None, work)

    # ------------------------------------------------------------ main flow
    async def _run(self, sid: str, sess: dict, text: str) -> None:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        steps = [["Understand (language model)", "in_progress"], ["Resolve names + decision models", "pending"],
                 ["Verification", "pending"], ["Policy decision", "pending"]]
        await self._plan(sid, [tuple(s) for s in steps])

        def emit(ev: dict) -> None:
            loop.call_soon_threadsafe(queue.put_nowait, ev)

        def work(conn: Any) -> dict:
            try:
                return pipeline.run(conn, text, sess["actor"], lang=sess["lang"], source="acp",
                                  session_id=f"acp-{sid}", on_event=emit)
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        fut = asyncio.ensure_future(self._in_thread(work))
        n = 0
        while True:
            ev = await queue.get()
            if ev is None:
                break
            n += 1
            kind = ev["type"]
            if kind == "mode" and ev["mode"] == "rules":
                await self._say(sid, "ℹ " + t("rules_header", sess["lang"]) + "\n")
            elif kind == "understand":
                steps[0][1], steps[1][1] = "completed", "in_progress"
                steps[0][0] = f"Understood ({ev['method']}): " + (", ".join(ev["actions"]) or ev["kind"])
                await self._plan(sid, [tuple(s) for s in steps])
            elif kind == "proposal":
                p = ev["proposal"]
                cid = f"p{p['id']}"
                await self._tool_start(sid, cid, f"#{p['id']} {p['summary']}", TOOL_KIND.get("write", "other"),
                                       {"why": p.get("why", "")})
                await self._tool_done(sid, cid, p.get("why") or p["status"])
            elif kind == "verify":
                steps[1][1], steps[2][1] = "completed", "in_progress"
                await self._plan(sid, [tuple(s) for s in steps])
            elif kind == "verdicts":
                p = ev["proposal"]
                verdicts = "; ".join(f"{v['verifier']}({v.get('model') or '-'}): {v['verdict']} {v['reason']}"
                                     for v in p["verdicts"])
                cid = f"v{p['id']}"
                await self._tool_start(sid, cid, f"verify #{p['id']} · {p['summary']}", "think")
                await self._tool_done(sid, cid, verdicts or "-")
            elif kind == "done":
                for s in steps:
                    s[1] = "completed"
                await self._plan(sid, [tuple(s) for s in steps])
        result = await fut
        await self._say(sid, result["answer"])
        pending = [p for p in result["proposals"] if p["status"] == "pending"]
        if pending and not sess["cancelled"]:
            await self._ask(sid, sess, [p["id"] for p in pending])

    async def _ask(self, sid: str, sess: dict, ids: list[int]) -> None:
        """Ask the operator about each waiting proposal (ACP session/request_permission)."""
        lang = sess["lang"]
        for pid in ids:
            p = await self._in_thread(proposals.get, pid)
            if not p or p["status"] != "pending":
                continue
            verdicts = "\n".join(f"• {v['verifier']} ({v.get('model') or '-'}): {v['verdict']} — {v['reason']}"
                                 for v in p["verdict_list"]) or "• —"
            details = (f"{p['summary']}\nRisk: {p['risk']} · source: {p['source']}\n"
                       f"Reason: {p['rationale'] or '-'}\nVerifiers:\n{verdicts}\n"
                       f"Arguments: {json.dumps(p['args_obj'], ensure_ascii=False)}")
            resp = await self.client.request_permission(
                session_id=sid,
                tool_call=ToolCallUpdate(tool_call_id=f"proposal-{pid}", title=f"#{pid} {p['summary']}", kind="edit",
                                         status="pending", content=[ContentToolCallContent(type="content",
                                                                                           content=_text(details))]),
                options=[PermissionOption(option_id="approve", name=t("btn_approve", lang), kind="allow_once"),
                         PermissionOption(option_id="reject", name=t("btn_reject", lang), kind="reject_once")])
            chosen = getattr(resp.outcome, "option_id", None)
            actor = sess["actor"]
            if chosen == "approve":
                done = await self._in_thread(lambda c: proposals.approve(c, pid, actor, lang))
                await self._say(sid, f"\n{'✅' if done['status'] == 'executed' else '⚠'} #{pid}: {done['status']}"
                                     + (f" — {'; '.join(done['guard_list'])}" if done["guard_list"] else ""))
            else:
                await self._in_thread(lambda c: proposals.reject(c, pid, actor, "ACP operator", lang))
                await self._say(sid, f"\n✖ #{pid}: rejected")

    async def _command(self, sid: str, sess: dict, text: str) -> None:
        cmd, _, arg = text.partition(" ")
        cmd, arg, lang = cmd.lower(), arg.strip().lower(), sess["lang"]
        actor = sess["actor"]
        if cmd == "/status":
            await self._say(sid, await self._in_thread(lambda c: rules.chat_answer(
                c, prj.default_project_id(c), lang, actor)))
        elif cmd == "/approvals":
            ids = await self._in_thread(lambda c: [p["id"] for p in proposals.listing(c, status="pending")])
            await self._say(sid, t("rules_pending", lang, n=len(ids)))
            await self._ask(sid, sess, list(reversed(ids)))
        elif cmd == "/autopilot":
            await self._tool_start(sid, "autopilot", "autopilot cycle", "think")
            res = await self._in_thread(lambda c: autopilot.cycle(c, force=True))
            await self._tool_done(sid, "autopilot", json.dumps(res, ensure_ascii=False))
            latest = await self._in_thread(lambda c: proposals.listing(c, limit=10))
            lines = pipeline.outcome_lines([p for p in latest if p["status"] != "draft"][:10], lang)
            await self._say(sid, "\n".join(lines) or json.dumps(res, ensure_ascii=False))
        elif cmd == "/report":
            def make(c: Any) -> str:
                pid = prj.default_project_id(c)
                summary = reporter.generate(c, pid, lang)
                data = rep.collect(c, pid, lang, {**summary, "sentences": summary["sentences"]})
                out = config.DATA_DIR / "reports"
                out.mkdir(parents=True, exist_ok=True)
                stamp = db.utcnow().strftime("%Y%m%d-%H%M")
                (out / f"raport-{pid}-{stamp}.pdf").write_bytes(rep.pdf(data))
                (out / f"raport-{pid}-{stamp}-csv.zip").write_bytes(rep.csv_zip(data))
                lines = [f"• {s['text']} " + " ".join(f"[#{x}]" for x in s["cites"])
                         + (" ⚠" if s.get("supported") is False else "") for s in summary["sentences"]]
                return (f"{t('r_summary', lang)} ({summary['method']}):\n" + "\n".join(lines) +
                        f"\n\nPDF: {out / f'raport-{pid}-{stamp}.pdf'}\nCSV: {out / f'raport-{pid}-{stamp}-csv.zip'}")
            await self._tool_start(sid, "report", "report: summary + PDF + CSV", "think")
            msg = await self._in_thread(make)
            await self._tool_done(sid, "report", "ok")
            await self._say(sid, msg)
        elif cmd == "/verify":
            res = await self._in_thread(logbook.verify_chain)
            await self._say(sid, (t("r_chain_ok", lang, n=res["checked"], head=res.get("head", "")[:16]) if res["ok"]
                                  else t("r_chain_bad", lang, id=res["first_bad_id"])))
        elif cmd == "/offline":
            on = arg in ("on", "1", "true", "tak")
            await self._in_thread(lambda c: db.set_setting(c, "cloud_off", "1" if on else "0"))
            llm.set_force_offline(on)
            await self._say(sid, "AI: " + ("cloud cut off: local model (Ollama) if running, otherwise rule mode" if on
                                           else "cloud restored"))
        elif cmd == "/lang" and arg in config.LANGS:
            sess["lang"] = arg
            await self._say(sid, f"Language: {arg}")
        else:
            await self._say(sid, HELP.get(lang, HELP["en"]))


def main() -> None:
    ensure_database()
    log.info("Łącznik ACP agent starting (db %s)", config.DB_PATH)
    asyncio.run(run_agent(LacznikAgent()))


if __name__ == "__main__":
    main()
