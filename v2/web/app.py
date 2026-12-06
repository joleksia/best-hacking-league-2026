"""Łącznik v2 web portal: FastAPI + Jinja2, server-rendered, no build step.

Every change goes through one handler, POST /do/<tool>: form fields become the tool's arguments, the tool or recipe
runs as the signed-in person, and the result (done, warnings, suggestions) comes back as a flash message. A big
change (recipes.BigChange) shows a confirm page with the warning, the safer suggestion and a Force button.

Run (from the repo root):  make   (= python -m v2 serve; the first start loads the demo)  -> http://127.0.0.1:8090
"""
from __future__ import annotations

import base64
import hashlib
import inspect
import json
import os
import secrets
import sqlite3
import threading
import typing
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from fastapi import FastAPI, File, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .. import approvals, autopilot, clock, db, recipes, reports, rules, settings_tree
from ..recipes import BigChange
from ..tools import REGISTRY, ToolError, info, verify_log
from ..tools.base import VOLUNTEER_TOOLS, log, row, rows
from ..tools.incidents import members
from ..tools.tasks import assigned
from ..ai import router as ai_router
from ..ai import speech
from ..ai import llm
from . import i18n

HERE = Path(__file__).parent
TZ = ZoneInfo(os.environ.get("LACZNIK_TZ", "Europe/Warsaw"))
COOKIE, FLASH = "lz2", "lz2_flash"
SESSION_H = 12
SHELTER_POINTS_ZOOM, SHELTER_POINTS_MAX = 12, 4000     # PSP map layer: points from this zoom, else clusters
INCIDENT_TYPES = ("flood", "fire", "earthquake", "accident", "derailment", "refugees", "other")


# ---------------------------------------------------------------- app and database
def create_app(db_path: str | Path | None = None, run_autopilot: bool | None = None) -> FastAPI:
    path = Path(db_path) if db_path else db.DATA_DIR / "lacznik.db"
    db.connect(path).close()                              # create tables and default settings once
    if run_autopilot is None:
        run_autopilot = os.environ.get("LACZNIK_V2_AUTOPILOT", "1") == "1"
    stop = threading.Event()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if run_autopilot:
            threading.Thread(target=_autopilot_loop, args=(path, stop), daemon=True).start()
        yield
        stop.set()

    app = FastAPI(title="Łącznik v2", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.db_path = path
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    _routes(app)
    return app


def _open(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


def _autopilot_loop(path: Path, stop: threading.Event) -> None:
    """The decision tree's model-free branch, every autopilot_every_min minutes (TREE 7.2)."""
    while not stop.is_set():
        conn = _open(path)
        try:
            autopilot.run_cycle(conn)
            every = db.rule(conn, "autopilot_every_min")
        except Exception as e:                            # never let the loop die; the log shows the error
            print(f"autopilot cycle failed: {e!r}", flush=True)
            every = 5
        finally:
            conn.close()
        stop.wait(every * 60)


# ---------------------------------------------------------------- templates
templates = Jinja2Templates(directory=str(HERE / "templates"))


def _lt(value: str | None, fmt: str = "%d.%m %H:%M") -> str:
    """Stored times are naive UTC; show them in local time."""
    if not value:
        return "—"
    from datetime import timezone
    return clock.parse(value).replace(tzinfo=timezone.utc).astimezone(TZ).strftime(fmt)


def _num(v) -> str:
    if v is None:
        return "—"
    f = float(v)
    return f"{f:,.0f}".replace(",", " ") if f == int(f) else f"{f:g}"


templates.env.filters["lt"] = _lt
templates.env.filters["n"] = _num
templates.env.globals["LANGS"] = i18n.LANGS


def _render(request: Request, name: str, ctx: dict, status: int = 200) -> HTMLResponse:
    lang = _lang(request)
    user = request.state.user
    conn = request.state.conn
    base = {"request": request, "user": user, "lang": lang, "_": i18n.translator(lang),
            "is_supervisor": bool(user and user["role"] == "supervisor"), "flash": _read_flash(request),
            "path": request.url.path, "now_local": _lt(clock.iso(clock.now()), "%H:%M")}
    if user:
        base["pending_count"] = conn.execute("SELECT COUNT(*) FROM approvals WHERE status = 'pending'").fetchone()[0]
        base["autonomy"] = approvals.autonomy(conn)
        base["ai_mode"] = llm.mode("main")             # the badge says what really answers, not just the switch
        base["alerts_open"] = conn.execute("SELECT COUNT(*) FROM alerts WHERE closed_at IS NULL").fetchone()[0]
    resp = templates.TemplateResponse(request, name, {**base, **ctx}, status_code=status)
    if request.cookies.get(FLASH):
        resp.delete_cookie(FLASH)
    return resp


def _lang(request: Request) -> str:
    lang = request.cookies.get("lang", "")
    if lang in i18n.LANGS:
        return lang
    accept = request.headers.get("accept-language", "")[:2].lower()
    return accept if accept in i18n.LANGS else "pl"


# ---------------------------------------------------------------- flash messages (one cookie, read once)
def _flash(resp: Response, kind: str, lines: list[str] | str) -> Response:
    lines = [lines] if isinstance(lines, str) else lines
    payload = base64.urlsafe_b64encode(json.dumps({"kind": kind, "lines": lines[:12]}).encode()).decode()
    resp.set_cookie(FLASH, payload, max_age=60, httponly=True, samesite="lax")
    return resp


def _read_flash(request: Request) -> dict | None:
    raw = request.cookies.get(FLASH)
    if not raw:
        return None
    try:
        return json.loads(base64.urlsafe_b64decode(raw.encode()))
    except ValueError:
        return None


def _back(request: Request, fallback: str = "/") -> str:
    """Redirect target from the form's 'next' field or the referer; only paths on this site."""
    target = ""
    form_next = getattr(request.state, "next", "")
    for cand in (form_next, request.headers.get("referer", "")):
        if cand:
            u = urlparse(cand)
            target = u.path + (f"?{u.query}" if u.query else "")
            break
    return target if target.startswith("/") and not target.startswith("//") else fallback


# ---------------------------------------------------------------- auth
def _pin_hash(pin: str, person_id: int) -> str:
    return hashlib.sha256(f"{person_id}:{pin}".encode()).hexdigest()   # demo; same as seed.pin_hash


def _user(conn: sqlite3.Connection, token: str | None) -> dict | None:
    if not token:
        return None
    return row(conn, "SELECT p.* FROM sessions s JOIN people p ON p.id = s.person_id "
                     "WHERE s.token = ? AND s.expires > ? AND p.active = 1", (token, clock.iso(clock.now())))


# ---------------------------------------------------------------- form -> tool arguments
def _convert(name: str, annotation, values: list[str]):
    """Turn form strings into the tool's argument types (by its annotations)."""
    text = values[-1].strip() if values else ""
    ann = annotation if isinstance(annotation, str) else getattr(annotation, "__name__", str(annotation))
    ann = ann.replace("typing.", "")
    if "list[int]" in ann:
        return [int(v) for vs in values for v in vs.replace(",", " ").split() if v.strip()]
    if "list[str]" in ann:
        return [v.strip() for vs in values for v in vs.split(",") if v.strip()]
    if "dict[str, int]" in ann:                           # "first aid:2, driver" -> {"first aid": 2, "driver": 1}
        out = {}
        for part in text.split(","):
            if part.strip():
                k, _, lvl = part.partition(":")
                out[k.strip().lower()] = int(lvl) if lvl.strip().isdigit() else 1
        return out
    if text == "" and "None" in ann:
        return None
    if ann.startswith("bool"):
        return text.lower() in ("1", "true", "on", "yes")
    if ann.startswith("int"):
        return int(float(text))
    if ann.startswith("float"):
        return float(text.replace(",", "."))
    return text


def _args_for(fn, form) -> dict:
    hints = typing.get_type_hints(fn) if not isinstance(fn, type) else {}
    sig = inspect.signature(fn)
    args = {}
    for pname, p in list(sig.parameters.items())[2:]:      # skip conn, actor
        if pname in form:
            values = form.getlist(pname)
            if not any(v.strip() for v in values) and p.default is not inspect.Parameter.empty:
                continue
            args[pname] = _convert(pname, hints.get(pname, p.annotation), values)
    return args


def _say(out: dict) -> tuple[str, list[str]]:
    lines = [*out.get("done", [])]
    lines += [f"⚠ {w}" for w in out.get("warnings", [])]
    lines += [f"→ {s}" for s in out.get("suggestions", [])]
    kind = "warn" if out.get("warnings") else "ok"
    return kind, lines or ["OK"]


def run_tool(conn: sqlite3.Connection, actor: dict, name: str, args: dict) -> dict:
    """Recipes hold their own transaction; atomic tools get one here."""
    t = REGISTRY[name]
    if t.kind == "recipe":
        return t.fn(conn, actor, **args)
    with db.tx(conn):
        out = t.fn(conn, actor, **args)
    if isinstance(out, list):
        return {"done": [f"{len(out)} found"]}
    msg = {"done": [f"{name.replace('_', ' ')}: OK"], "warnings": out.get("warnings", []) if isinstance(out, dict) else []}
    return msg


# ---------------------------------------------------------------- page data
def _fat(conn, pid) -> dict:
    f = rules.fatigue(conn, pid)
    f["level"] = rules.level(conn, f["pct"])
    f["color"] = {"ok": "green", "warn": "amber", "release": "red"}[f["level"]]
    return f


def _people(conn, where: str = "1=1", args: tuple = ()) -> list[dict]:
    out = rows(conn, f"SELECT p.*, (SELECT t.title FROM assignments a JOIN tasks t ON t.id = a.task_id "
                     f"WHERE a.person_id = p.id AND a.ended_at IS NULL LIMIT 1) AS task_title, "
                     f"(SELECT a.task_id FROM assignments a WHERE a.person_id = p.id AND a.ended_at IS NULL "
                     f"LIMIT 1) AS task_id, "
                     f"(SELECT group_concat(skill || ' ' || level, ', ') FROM person_skills s "
                     f"WHERE s.person_id = p.id) AS skills FROM people p WHERE {where} ORDER BY p.name", args)
    for p in out:
        p["fatigue"] = _fat(conn, p["id"])
    return out


def _incident_summary(conn, inc: dict) -> dict:
    iid = inc["id"]
    inc["open_tasks"] = conn.execute("SELECT COUNT(*) FROM tasks WHERE incident_id = ? AND status != 'done'",
                                     (iid,)).fetchone()[0]
    inc["working"] = conn.execute("SELECT COUNT(*) FROM assignments a JOIN tasks t ON t.id = a.task_id "
                                  "WHERE t.incident_id = ? AND a.ended_at IS NULL", (iid,)).fetchone()[0]
    inc["victims"] = info.victim_totals(conn, iid)
    lead = row(conn, "SELECT p.name FROM incident_members m JOIN people p ON p.id = m.person_id "
                     "WHERE m.incident_id = ? AND m.role = 'lead'", (iid,))
    inc["lead_name"] = lead["name"] if lead else None
    inc["alerts"] = conn.execute("SELECT COUNT(*) FROM alerts WHERE incident_id = ? AND closed_at IS NULL",
                                 (iid,)).fetchone()[0]
    return inc


def _approval_view(conn, a: dict) -> dict:
    a["args_obj"] = json.loads(a["args"] or "{}")
    a["result_obj"] = json.loads(a["result"]) if a.get("result") else None
    who = row(conn, "SELECT name FROM people WHERE id = ?", (a["decided_by"],)) if a.get("decided_by") else None
    a["decided_by_name"] = who["name"] if who else None
    return a


def _log_view(conn, entries: list[dict]) -> list[dict]:
    names = {r["id"]: r["name"] for r in rows(conn, "SELECT id, name FROM people")}
    for e in entries:
        e["actor"] = names.get(e["actor_id"], "autopilot") if e["actor_id"] else "autopilot"
        if e["kind"] == "voice_note" and e.get("data"):
            e["voice"] = json.loads(e["data"]).get("voice_note")
    return entries


# ---------------------------------------------------------------- routes
def _routes(app: FastAPI) -> None:
    _HISTORY: dict[int, list[dict]] = {}   # assistant exchanges per PERSON (survives re-login, not a restart), last 12

    @app.middleware("http")
    async def per_request(request: Request, call_next):
        if request.url.path.startswith("/static"):
            return await call_next(request)
        conn = _open(app.state.db_path)
        request.state.conn = conn
        request.state.user = _user(conn, request.cookies.get(COOKIE))
        request.state.next = ""
        try:
            open_paths = ("/login", "/lang")
            if not request.state.user and request.url.path not in open_paths:
                return RedirectResponse("/login", 303)
            return await call_next(request)
        finally:
            conn.close()

    def sup_only(request: Request) -> Response | None:
        if request.state.user["role"] != "supervisor":
            return _flash(RedirectResponse("/me", 303), "err", i18n.t(_lang(request), "only_supervisors"))
        return None

    # ------------------------------------------------------------ login
    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request):
        conn = request.state.conn
        people = rows(conn, "SELECT id, name, role FROM people WHERE active = 1 AND pin_hash IS NOT NULL "
                            "ORDER BY role = 'supervisor' DESC, name")
        return _render(request, "login.html", {"people": people})

    @app.post("/login")
    async def login(request: Request):
        conn = request.state.conn
        form = await request.form()
        pid = int(form.get("person_id") or 0)
        p = row(conn, "SELECT * FROM people WHERE id = ? AND active = 1", (pid,))
        if not p or not p["pin_hash"] or not secrets.compare_digest(p["pin_hash"], _pin_hash(str(form.get("pin", "")), pid)):
            return _flash(RedirectResponse("/login", 303), "err", i18n.t(_lang(request), "login_failed"))
        token = secrets.token_urlsafe(24)
        conn.execute("DELETE FROM sessions WHERE expires < ?", (clock.iso(clock.now()),))
        conn.execute("INSERT INTO sessions VALUES (?, ?, ?)",
                     (token, pid, clock.iso(clock.now() + timedelta(hours=SESSION_H))))
        resp = RedirectResponse("/" if p["role"] == "supervisor" else "/me", 303)
        resp.set_cookie(COOKIE, token, max_age=SESSION_H * 3600, httponly=True, samesite="lax")
        return resp

    @app.get("/logout")
    def logout(request: Request):
        request.state.conn.execute("DELETE FROM sessions WHERE token = ?", (request.cookies.get(COOKIE),))
        resp = RedirectResponse("/login", 303)
        resp.delete_cookie(COOKIE)
        return resp

    @app.post("/lang")
    async def set_lang(request: Request):
        form = await request.form()
        lang = form.get("lang") if form.get("lang") in i18n.LANGS else "pl"
        resp = RedirectResponse(_back(request), 303)
        resp.set_cookie("lang", lang, max_age=365 * 86400, samesite="lax")
        return resp

    # ------------------------------------------------------------ the one write handler
    @app.post("/do/{name}")
    async def do(request: Request, name: str):
        conn, user = request.state.conn, request.state.user
        form = await request.form()
        request.state.next = form.get("next", "")
        lang = _lang(request)
        if name not in REGISTRY or REGISTRY[name].kind == "read":
            return _flash(RedirectResponse(_back(request), 303), "err", f"Unknown action {name}.")
        if user["role"] != "supervisor" and name not in VOLUNTEER_TOOLS:
            return _flash(RedirectResponse(_back(request), 303), "err", i18n.t(lang, "only_supervisors"))
        fn = REGISTRY[name].fn
        try:
            args = _args_for(fn, form)
        except (ValueError, TypeError) as e:
            return _flash(RedirectResponse(_back(request), 303), "err", f"{i18n.t(lang, 'bad_input')}: {e}")
        try:
            out = run_tool(conn, user, name, args)
        except BigChange as e:
            fields = [(k, v) for k, v in form.multi_items() if k != "force"]
            return _render(request, "confirm.html", {"message": str(e), "action": f"/do/{name}", "fields": fields,
                                                     "back": _back(request)})
        except ToolError as e:
            return _flash(RedirectResponse(_back(request), 303), "err", str(e))
        kind, lines = _say(out)
        target = _back(request)
        if name == "open_incident" and out.get("incident_id"):
            target = f"/projects/{out['incident_id']}"
        if name == "delete_incident":
            target = "/projects"
        return _flash(RedirectResponse(target, 303), kind, lines)

    # ------------------------------------------------------------ dashboard
    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request, project: str = ""):
        if request.state.user["role"] != "supervisor":
            return RedirectResponse("/me", 303)
        conn = request.state.conn
        active = [_incident_summary(conn, i) for i in rows(conn, "SELECT * FROM incidents WHERE status != 'closed' "
                                                                 "ORDER BY started_at DESC")]
        current = next((i for i in active if str(i["id"]) == project), None)
        shown = [current] if current else active
        ids = [i["id"] for i in shown]
        q = ",".join("?" * len(ids)) or "NULL"
        people = _people(conn, "p.active = 1")
        in_scope = {r[0] for r in conn.execute(f"SELECT person_id FROM incident_members WHERE incident_id IN ({q})", ids)}
        on_duty = [p for p in people if p["duty"] == "on" and (not current or p["id"] in in_scope)]
        tired = sorted(on_duty, key=lambda p: -p["fatigue"]["pct"])[:6]
        free = [p for p in people if p["role"] == "volunteer" and not p["task_id"] and
                (p["duty"] != "resting" or not p["resting_until"] or p["resting_until"] <= clock.iso(clock.now()))]
        pending = [_approval_view(conn, a) for a in approvals.pending(conn, current["id"] if current else None)][:6]
        points = [{"lat": i["lat"], "lon": i["lon"], "name": i["name"], "kind": "incident", "id": i["id"],
                   "sub": f"{i['open_tasks']} tasks · {i['working']} working"} for i in shown if i["lat"]]
        points += [{"lat": p["lat"], "lon": p["lon"], "name": p["name"], "kind": p["kind"], "id": p["id"], "sub": p["kind"]}
                   for p in rows(conn, f"SELECT * FROM places WHERE lat IS NOT NULL AND (incident_id IS NULL OR "
                                       f"incident_id IN ({q}))", ids)]
        alerts = rows(conn, f"SELECT * FROM alerts WHERE closed_at IS NULL AND (incident_id IN ({q}) OR incident_id "
                            f"IS NULL) ORDER BY CASE level WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END, "
                            f"id DESC LIMIT 12", ids)
        recent = _log_view(conn, rows(conn, f"SELECT * FROM log WHERE incident_id IN ({q}) OR incident_id IS NULL "
                                            f"ORDER BY id DESC LIMIT 8", ids))
        last = row(conn, "SELECT value FROM settings WHERE key = 'state:autopilot_last'")
        return _render(request, "dashboard.html", {
            "active": active, "current": current, "shown": shown, "tired": tired, "pending": pending,
            "points": points, "alerts": alerts, "recent": recent, "autopilot_last": last["value"] if last else None,
            "counts": {"on_duty": len(on_duty), "free": len(free), "people": len(people),
                       "open_tasks": sum(i["open_tasks"] for i in shown),
                       "missing": sum(i["victims"].get("missing", 0) for i in shown)}})

    # ------------------------------------------------------------ projects
    @app.get("/projects", response_class=HTMLResponse)
    def projects(request: Request):
        conn = request.state.conn
        allp = [_incident_summary(conn, i) for i in rows(conn, "SELECT * FROM incidents ORDER BY status = 'closed', "
                                                               "started_at DESC")]
        return _render(request, "projects.html", {"projects": allp, "types": INCIDENT_TYPES,
                                                  "presets": settings_tree.PRESETS})

    @app.get("/projects/{iid}", response_class=HTMLResponse)
    def project(request: Request, iid: int):
        conn = request.state.conn
        inc = row(conn, "SELECT * FROM incidents WHERE id = ?", (iid,))
        if not inc:
            return _flash(RedirectResponse("/projects", 303), "err", "No such project.")
        _incident_summary(conn, inc)
        tasks = rows(conn, "SELECT * FROM tasks WHERE incident_id = ? ORDER BY status = 'done', id", (iid,))
        for t in tasks:
            t["team"] = assigned(conn, t["id"])
            for a in t["team"]:
                a["fatigue"] = _fat(conn, a["person_id"])
            t["check"] = row(conn, "SELECT id FROM approvals WHERE task_id = ? AND kind = 'task_check' AND status = "
                                   "'pending'", (t["id"],))
        team = members(conn, iid)
        for m in team:
            m["fatigue"] = _fat(conn, m["id"])
        free = [p for p in _people(conn, "p.active = 1 AND p.role = 'volunteer'") if not p["task_id"]]
        stock = rows(conn, "SELECT pl.name AS place, i.name AS item, i.unit, i.min_level, s.qty FROM stock s "
                           "JOIN places pl ON pl.id = s.place_id JOIN items i ON i.id = s.item_id "
                           "WHERE pl.incident_id = ? ORDER BY pl.name, i.name", (iid,))
        victims = rows(conn, "SELECT * FROM victims WHERE incident_id = ? AND name IS NOT NULL ORDER BY status, name",
                       (iid,))
        notes = rows(conn, "SELECT n.*, p.name AS person FROM incident_notes n LEFT JOIN people p ON p.id = n.person_id "
                           "WHERE n.incident_id = ? ORDER BY n.id DESC LIMIT 20", (iid,))
        alerts = rows(conn, "SELECT * FROM alerts WHERE incident_id = ? AND closed_at IS NULL ORDER BY id DESC", (iid,))
        entries = _log_view(conn, rows(conn, "SELECT * FROM log WHERE incident_id = ? ORDER BY id DESC LIMIT 15", (iid,)))
        skills = [r[0] for r in conn.execute("SELECT DISTINCT skill FROM person_skills ORDER BY skill")]
        return _render(request, "project.html", {
            "p": inc, "tasks": tasks, "team": team, "free": free, "stock": stock, "victims": victims,
            "notes": notes, "alerts": alerts, "entries": entries, "skills": skills,
            "preset_hint": inc["type"] if inc["type"] in settings_tree.PRESETS else None})

    # ------------------------------------------------------------ people (Organization)
    @app.get("/projects/{iid}/report.pdf")
    def project_report_pdf(request: Request, iid: int):
        """PDF: facts, tables, the log, and an AI summary where every sentence cites log entries [#id]."""
        if (r := sup_only(request)):
            return r
        try:
            d, summ = reports.build(request.state.conn, iid, _lang(request))
        except KeyError:
            return Response(status_code=404)
        name = f"raport-{iid}-{clock.now().strftime('%Y%m%d-%H%M')}.pdf"
        return Response(reports.pdf(d, summ, _lang(request)), media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/projects/{iid}/report.zip")
    def project_report_csv(request: Request, iid: int):
        """CSV files (summary, tasks, people, stock, victims, log) in one zip."""
        if (r := sup_only(request)):
            return r
        try:
            d, summ = reports.build(request.state.conn, iid, _lang(request))
        except KeyError:
            return Response(status_code=404)
        name = f"raport-{iid}-{clock.now().strftime('%Y%m%d-%H%M')}-csv.zip"
        return Response(reports.csv_zip(d, summ), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/people", response_class=HTMLResponse)
    def people_page(request: Request):
        if (r := sup_only(request)):
            return r
        conn = request.state.conn
        return _render(request, "people.html", {
            "people": _people(conn), "incidents": rows(conn, "SELECT id, name FROM incidents WHERE status = 'active'"),
            "missing": rows(conn, "SELECT * FROM missing_info WHERE filled_at IS NULL AND subject LIKE 'person:%'")})

    @app.get("/people/{pid}", response_class=HTMLResponse)
    def person_page(request: Request, pid: int):
        if (r := sup_only(request)):
            return r
        conn = request.state.conn
        found = _people(conn, "p.id = ?", (pid,))
        if not found:
            return _flash(RedirectResponse("/people", 303), "err", "No such person.")
        p = found[0]
        open_tasks = rows(conn, "SELECT t.id, t.title, i.name AS incident FROM tasks t JOIN incidents i ON "
                                "i.id = t.incident_id WHERE t.status != 'done' AND i.status = 'active' ORDER BY i.id, t.id")
        entries = _log_view(conn, rows(conn, "SELECT * FROM log WHERE data LIKE ? OR actor_id = ? ORDER BY id DESC "
                                             "LIMIT 15", (f'%"person_id": {pid}%', pid)))
        missing = rows(conn, "SELECT * FROM missing_info WHERE subject = ? AND filled_at IS NULL", (f"person:{pid}",))
        duty = rows(conn, "SELECT * FROM duty_log WHERE person_id = ? ORDER BY id DESC LIMIT 8", (pid,))
        return _render(request, "person.html", {"p": p, "open_tasks": open_tasks, "entries": entries,
                                                "missing": missing, "duty": duty})

    # ------------------------------------------------------------ supplies
    @app.get("/supplies", response_class=HTMLResponse)
    def supplies(request: Request):
        conn = request.state.conn
        places = rows(conn, "SELECT pl.*, i.name AS incident FROM places pl LEFT JOIN incidents i ON "
                            "i.id = pl.incident_id ORDER BY pl.kind, pl.name")
        items = rows(conn, "SELECT * FROM items ORDER BY name")
        qty = {(r["item_id"], r["place_id"]): r["qty"] for r in rows(conn, "SELECT * FROM stock")}
        assets = rows(conn, "SELECT a.*, pl.name AS place FROM assets a LEFT JOIN places pl ON pl.id = a.place_id "
                            "ORDER BY a.kind, a.name")
        return _render(request, "supplies.html", {
            "places": places, "items": items, "qty": qty, "assets": assets,
            "incidents": rows(conn, "SELECT id, name FROM incidents WHERE status = 'active'")})

    # ------------------------------------------------------------ approvals
    @app.get("/approvals", response_class=HTMLResponse)
    def approvals_page(request: Request):
        if (r := sup_only(request)):
            return r
        conn = request.state.conn
        pending = [_approval_view(conn, a) for a in approvals.pending(conn)]
        done = [_approval_view(conn, a) for a in rows(conn, "SELECT * FROM approvals WHERE status != 'pending' "
                                                            "ORDER BY id DESC LIMIT 30")]
        return _render(request, "approvals.html", {"pending": pending, "done": done})

    @app.post("/approvals/{aid}")
    async def decide(request: Request, aid: int):
        if (r := sup_only(request)):
            return r
        conn = request.state.conn
        form = await request.form()
        request.state.next = form.get("next", "")
        answer = {}
        if form.get("finished"):
            answer["finished"] = True
        if form.get("extend_h"):
            try:
                answer["extend_h"] = float(str(form.get("extend_h")).replace(",", "."))
            except ValueError:
                pass
        try:
            out = approvals.decide(conn, request.state.user, aid, form.get("approve") == "1", answer)
        except ToolError as e:
            return _flash(RedirectResponse(_back(request, "/approvals"), 303), "err", str(e))
        if out["status"] == "failed":
            return _flash(RedirectResponse(_back(request, "/approvals"), 303), "err", out["error"])
        kind, lines = _say(out) if out["status"] == "approved" else ("ok", [i18n.t(_lang(request), "rejected")])
        return _flash(RedirectResponse(_back(request, "/approvals"), 303), kind, lines)

    # ------------------------------------------------------------ volunteer portal (TREE 5)
    @app.get("/me", response_class=HTMLResponse)
    def me(request: Request):
        conn = request.state.conn
        u = request.state.user
        p = _people(conn, "p.id = ?", (u["id"],))[0]
        task = row(conn, "SELECT t.*, i.name AS incident FROM assignments a JOIN tasks t ON t.id = a.task_id "
                         "JOIN incidents i ON i.id = t.incident_id WHERE a.person_id = ? AND a.ended_at IS NULL", (u["id"],))
        if task:
            task["team"] = assigned(conn, task["id"])
            task["lead"] = any(a["person_id"] == u["id"] and a["is_lead"] for a in task["team"])
        incident = row(conn, "SELECT i.* FROM incidents i JOIN incident_members m ON m.incident_id = i.id "
                             "WHERE m.person_id = ? AND i.status = 'active' ORDER BY i.id DESC", (u["id"],))
        return _render(request, "me.html", {"p": p, "task": task, "incident": incident,
                                            "places": rows(conn, "SELECT name FROM places ORDER BY name")})

    @app.post("/me/report")
    async def me_report(request: Request):
        """Volunteer updates that are not a single tool: injured, victim, stock request, free text (TREE 5)."""
        conn, u = request.state.conn, request.state.user
        form = await request.form()
        kind = form.get("kind", "")
        lang = _lang(request)
        inc = row(conn, "SELECT i.id FROM incidents i JOIN incident_members m ON m.incident_id = i.id "
                        "WHERE m.person_id = ? AND i.status = 'active' ORDER BY i.id DESC", (u["id"],))
        iid = inc["id"] if inc else None
        try:
            if kind == "injured":
                out = recipes.release(conn, u, [u["id"]])
                with db.tx(conn):
                    info.alert_raise(conn, None, "critical", f"{u['name']} reports being injured and was released.",
                                     iid, key=f"injured:{u['id']}")
                lines = [i18n.t(lang, "me_injured_done"), *_say(out)[1]]
            elif kind == "victim":
                status = form.get("status", "injured")
                count = max(1, int(form.get("count") or 1))
                note = (form.get("note") or "").strip() or None
                name = (form.get("name") or "").strip() or None
                if not iid:
                    raise ToolError(i18n.t(lang, "me_no_incident"))
                args = {"incident_id": iid, "status": status, "count": count, "name": name, "note": note}
                summary = f"{u['name']} reports a victim: {status} x{count}" + (f" ({name})" if name else "")
                if approvals.autonomy(conn) == "autopilot":
                    out = recipes.update_victims(conn, None, **args)
                    lines = _say(out)[1]
                else:
                    with db.tx(conn):
                        approvals.propose(conn, "update_victims", args, summary, kind="report", incident_id=iid)
                        log(conn, u, "report", summary, incident_id=iid)
                    lines = [i18n.t(lang, "me_sent_for_approval")]
            elif kind == "stock":
                item, qty, place = (form.get("item") or "").strip(), form.get("qty") or "", (form.get("place") or "").strip()
                if not item or not qty:
                    raise ToolError(i18n.t(lang, "bad_input"))
                summary = f"{u['name']} requests {qty} x {item}" + (f" at {place}" if place else "")
                with db.tx(conn):
                    approvals.propose(conn, "", {"item": item, "qty": qty, "place": place}, summary, kind="report",
                                      incident_id=iid)
                    log(conn, u, "report", summary, incident_id=iid)
                lines = [i18n.t(lang, "me_sent_for_approval")]
            elif kind == "text":
                text = (form.get("text") or "").strip()
                if not text or not iid:
                    raise ToolError(i18n.t(lang, "me_no_incident") if not iid else i18n.t(lang, "bad_input"))
                out = ai_router.report(conn, u, iid, text)     # model: summary + importance (TREE 5)
                lines = ai_router.translate(conn, out["lines"], lang)
            else:
                raise ToolError(i18n.t(lang, "bad_input"))
        except ToolError as e:
            return _flash(RedirectResponse("/me", 303), "err", str(e))
        return _flash(RedirectResponse("/me", 303), "ok", lines)

    # ------------------------------------------------------------ assistant (TREE 2)
    @app.get("/assistant", response_class=HTMLResponse)
    def assistant_page(request: Request):
        conn = request.state.conn
        return _render(request, "assistant.html", {"history": _HISTORY.get(request.state.user["id"], []),
                                                   "ready": ai_router.model_ready(conn)})

    @app.post("/assistant")
    async def assistant_send(request: Request):
        conn, user = request.state.conn, request.state.user
        form = await request.form()
        text = (form.get("text") or "").strip()[:2000]
        if text:
            out = ai_router.handle(conn, user, text, _lang(request), history=_HISTORY.get(user["id"], []))
            _remember(request, {"text": text, **out})
        return RedirectResponse("/assistant", 303)

    def _public(entry: dict, lang: str, supervisor: bool = False) -> dict:
        """One exchange as JSON for the floating assistant (same fields the Assistant page shows)."""
        keep = ("text", "kind", "lines", "recipe", "args", "model", "english", "lang", "at")
        out = {k: entry.get(k) for k in keep if entry.get(k) is not None}
        out["lines"] = [str(x) for x in entry.get("lines") or []]
        meta = i18n.t(lang, "ak_" + str(entry.get("kind")))
        if entry.get("reason") and supervisor:
            meta += f" · {entry['reason']}"
        if entry.get("english") and entry.get("lang") not in (None, "en"):
            meta += f" · “{entry['english']}”"
        out["label"] = meta
        return out

    @app.get("/api/assistant")
    def api_assistant_history(request: Request):
        lang = _lang(request)
        sup = request.state.user["role"] == "supervisor"
        return {"messages": [_public(h, lang, sup) for h in _HISTORY.get(request.state.user["id"], [])]}

    @app.post("/api/assistant")
    async def api_assistant_send(request: Request):
        """The floating assistant: same router, same rules and same per-person conversation as POST /assistant."""
        conn, user = request.state.conn, request.state.user
        try:
            body = await request.json()
        except ValueError:
            body = {}
        text = str((body or {}).get("text") or "").strip()[:2000]
        lang = _lang(request)
        if not text:
            return JSONResponse({"error": i18n.t(lang, "bad_input")}, status_code=400)
        out = ai_router.handle(conn, user, text, lang, history=_HISTORY.get(user["id"], []))
        entry = {"text": text, **out}
        _remember(request, entry)
        return _public(entry, lang, user["role"] == "supervisor")

    @app.post("/assistant/clear")
    def assistant_clear(request: Request):
        """Forget this person's conversation (the model starts fresh; the log keeps everything)."""
        _HISTORY.pop(request.state.user["id"], None)
        return RedirectResponse("/assistant", 303)

    @app.post("/assistant/force")
    async def assistant_force(request: Request):
        """The Force button under a big change the assistant could not run (args are already resolved ids)."""
        conn, user = request.state.conn, request.state.user
        form = await request.form()
        name = form.get("recipe", "")
        lang = _lang(request)
        try:
            args = json.loads(form.get("args") or "{}")
        except ValueError:
            args = None
        if name not in REGISTRY or REGISTRY[name].kind == "read" or not isinstance(args, dict):
            return _flash(RedirectResponse("/assistant", 303), "err", i18n.t(lang, "bad_input"))
        if user["role"] != "supervisor" and name not in VOLUNTEER_TOOLS:
            return _flash(RedirectResponse("/assistant", 303), "err", i18n.t(lang, "only_supervisors"))
        if "force" in inspect.signature(REGISTRY[name].fn).parameters:
            args["force"] = True
        try:
            out = ai_router.execute(conn, user, name, args)
            entry = {"text": f"⚠ {i18n.t(lang, 'btn_force')}: {name.replace('_', ' ')}", "kind": "done",
                     "lines": ai_router.translate(conn, _say(out)[1], lang)}
        except ToolError as e:
            entry = {"text": name, "kind": "error", "lines": [str(e)]}
        _remember(request, entry)
        return RedirectResponse("/assistant", 303)

    @app.get("/api/poland.geojson")
    def api_poland(request: Request):
        """Voivodeship outlines (Natural Earth, public domain): the map's background when OSM tiles cannot load offline."""
        return FileResponse(HERE.parent / "assets" / "poland_voivodeships.geojson", media_type="application/geo+json")

    @app.get("/api/shelters")
    def api_shelters(request: Request, bbox: str = "", zoom: int = 6):
        """Official PSP refuge points (all of Poland) in the map's viewport. bbox = west,south,east,north.
        Zoomed out (or too many points): grid clusters {lat, lon, n, n24}; zoomed in: the points themselves."""
        conn = request.state.conn
        try:
            w, so, e, n = (float(x) for x in bbox.split(",")) if bbox else (-180.0, -90.0, 180.0, 90.0)
        except ValueError:
            return JSONResponse({"error": "bbox = west,south,east,north"}, status_code=400)
        zoom = max(0, min(int(zoom), 20))
        where, args = "lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?", (so, n, w, e)
        total, n24 = conn.execute(f"SELECT COUNT(*), COALESCE(SUM(availability = 'Całodobowa'), 0) FROM shelters "
                                  f"WHERE {where}", args).fetchone()
        if zoom >= SHELTER_POINTS_ZOOM and total <= SHELTER_POINTS_MAX:
            pts = rows(conn, f"SELECT id, lat, lon, address, availability FROM shelters WHERE {where}", args)
            return {"mode": "points", "total": total, "open_24h": n24, "points": pts}
        cell = 360.0 / (2 ** zoom) / 4                     # about 64 px at this zoom
        cl = rows(conn, f"SELECT AVG(lat) AS lat, AVG(lon) AS lon, COUNT(*) AS n, "
                        f"SUM(availability = 'Całodobowa') AS n24 FROM shelters WHERE {where} "
                        f"GROUP BY CAST((lat + 90) / ? AS INTEGER), CAST((lon + 180) / ? AS INTEGER)", (*args, cell, cell))
        return {"mode": "clusters", "total": total, "open_24h": n24, "clusters": cl}

    @app.post("/api/voice")
    def api_voice(request: Request, audio: UploadFile = File(...)):
        """Speech to text for any text box: cloud -> whisper.cpp -> voice note in the log (nothing is lost)."""
        conn, user = request.state.conn, request.state.user
        data = audio.file.read(speech.MAX_BYTES + 1)
        fmt = (audio.filename or "audio.wav").rsplit(".", 1)[-1].lower()[:5] or "wav"
        try:
            return speech.transcribe(conn, data, user, incident_id=ai_router._member_incident(conn, user["id"]), fmt=fmt)
        except speech.STTError as e:
            return JSONResponse({"error": str(e)}, status_code=400)

    @app.get("/voice/{name}")
    def voice_note(request: Request, name: str):
        if request.state.user["role"] != "supervisor":
            return Response(status_code=403)
        path = speech.voice_path(name)
        if not path:
            return Response(status_code=404)
        return FileResponse(path, media_type=speech.AUDIO_TYPES.get(path.suffix.lstrip("."), "audio/wav"))

    def _remember(request: Request, entry: dict) -> None:
        pid = request.state.user["id"]
        entry["at"] = clock.iso(clock.now())
        _HISTORY.setdefault(pid, []).append(entry)
        del _HISTORY[pid][:-12]

    # ------------------------------------------------------------ settings, decision tree, log
    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request):
        if (r := sup_only(request)):
            return r
        conn = request.state.conn
        last = row(conn, "SELECT value FROM settings WHERE key = 'state:autopilot_last'")
        return _render(request, "settings.html", {"chain": verify_log(conn), "autopilot_last": last["value"] if last else None,
                                                  "test": getattr(app.state, "last_test", None),
                                                  "stt": speech.status(conn), "llm": ai_router.llm.status(),
                                                  "every": db.rule(conn, "autopilot_every_min"),
                                                  "preset": settings_tree._value(conn, "preset")})

    @app.post("/settings/models-test")
    def settings_models_test(request: Request):
        """🩺 One tiny request per configured model and a ping per whisper.cpp server (what `make doctor` does), run
        by THIS server process, so it also shows whether this process read .env."""
        if (r := sup_only(request)):
            return r
        import httpx
        from .. import config
        conn = request.state.conn
        stt = []
        for tier, label, _fn in speech.engines(cloud_off=False):
            if label.startswith("whisper.cpp "):
                try:
                    with httpx.Client(timeout=2.0) as c:
                        ok = c.get(label.split(" ", 1)[1]).status_code < 500
                except httpx.HTTPError:
                    ok = False
                stt.append({"engine": label, "result": "ok" if ok else "not reachable"})
            elif not llm.online():
                stt.append({"engine": label, "result": "offline: no internet connection"})
            else:
                stt.append({"engine": label, "result": "key set" if os.environ.get("OPENROUTER_API_KEY") else "no key"})
        app.state.last_test = {"at": _lt(clock.iso(clock.now()), "%H:%M:%S"), "models": llm.doctor(), "stt": stt,
                               "env": list(config.loaded), "router": ai_router.selftest(conn, request.state.user)}
        return RedirectResponse("/settings#models", 303)

    @app.post("/settings/switch")
    async def settings_switch(request: Request):
        """Autonomy mode (logged). Offline is detected, not switched: unplug the network to show it."""
        if (r := sup_only(request)):
            return r
        conn = request.state.conn
        form = await request.form()
        request.state.next = form.get("next", "")
        try:
            with db.tx(conn):
                if form.get("autonomy"):
                    settings_tree.set_values(conn, request.state.user, {"autonomy": form.get("autonomy")})
        except ToolError as e:
            return _flash(RedirectResponse(_back(request, "/settings"), 303), "err", str(e))
        return _flash(RedirectResponse(_back(request, "/settings"), 303), "ok", i18n.t(_lang(request), "saved"))

    @app.post("/settings/autopilot-run")
    def autopilot_run(request: Request):
        if (r := sup_only(request)):
            return r
        report = autopilot.run_cycle(request.state.conn)
        return _flash(RedirectResponse(_back(request, "/settings"), 303), "ok",
                      report or [i18n.t(_lang(request), "autopilot_nothing")])

    @app.get("/settings/tree", response_class=HTMLResponse)
    def tree_page(request: Request):
        if (r := sup_only(request)):
            return r
        conn = request.state.conn
        return _render(request, "tree.html", {"branches": {b["id"]: b for b in settings_tree.tree(conn)},
                                              "presets": settings_tree.PRESETS,
                                              "preset_keys": settings_tree.PRESET_KEYS,
                                              "preset": settings_tree._value(conn, "preset")})

    @app.post("/settings/tree")
    async def tree_save(request: Request):
        if (r := sup_only(request)):
            return r
        conn = request.state.conn
        form = await request.form()
        lang = _lang(request)
        try:
            with db.tx(conn):
                if form.get("preset"):
                    out = settings_tree.apply_preset(conn, request.state.user, form.get("preset"))
                else:
                    changes = {k: form.get(k) for k in settings_tree.VARS if form.get(k) not in (None, "")}
                    out = settings_tree.set_values(conn, request.state.user, changes, (form.get("why") or "").strip())
        except ToolError as e:
            return _flash(RedirectResponse("/settings/tree", 303), "err", str(e))
        changed = out["changed"]
        msg = [f"{k}: {v}" for k, v in changed.items()] or [i18n.t(lang, "no_changes")]
        return _flash(RedirectResponse("/settings/tree", 303), "ok", [i18n.t(lang, "saved"), *msg])

    @app.get("/log", response_class=HTMLResponse)
    def log_page(request: Request, project: str = "", before: int = 0):
        if (r := sup_only(request)):
            return r
        conn = request.state.conn
        where, args = ["1=1"], []
        if project.isdigit():
            where.append("incident_id = ?")
            args.append(int(project))
        if before:
            where.append("id < ?")
            args.append(before)
        entries = _log_view(conn, rows(conn, f"SELECT * FROM log WHERE {' AND '.join(where)} ORDER BY id DESC "
                                             f"LIMIT 100", tuple(args)))
        return _render(request, "log.html", {"entries": entries, "chain": verify_log(conn), "project": project,
                                             "incidents": rows(conn, "SELECT id, name FROM incidents ORDER BY id DESC")})
