"""Web app: FastAPI + Jinja2 templates, no JavaScript framework.

Runs on the coordination laptop; phones on the same Wi-Fi/LAN open http://<laptop-ip>:8000.
Pages are rendered on the server (works on any phone browser); small vanilla JS handles
the map, the assistant chat and notification polling.
"""
from __future__ import annotations

import io
import json
import logging
import secrets
import threading
import time
import uuid
from contextlib import asynccontextmanager
from functools import partial
from typing import Any
from urllib.parse import quote, unquote

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .. import __version__, config, db, logbook
from ..__main__ import _lan_ips
from ..ai import autopilot, llm, pipeline, proposals, reporter, trace
from ..i18n import LANG_NAMES, local, t
from ..services import ServiceError
from ..services import fatigue as fat
from ..services import inventory as inv
from ..services import notify
from ..services import people as ppl
from ..services import projects as prj
from ..services import reports as rep
from ..services import shelters as shl
from ..services import situation
from ..services import speech

log = logging.getLogger("lacznik.web")
WEB_DIR = config.PACKAGE_DIR / "web"
templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))
templates.env.filters["lt"] = lambda v, fmt="%d.%m %H:%M": local(v, fmt)
templates.env.filters["n"] = lambda v: inv._fmt(float(v)) if v is not None else "—"
templates.env.filters["pj"] = lambda v, indent=1: json.dumps(v, ensure_ascii=False, default=str,
                                                             indent=indent or None)
DEMO = config.env("LACZNIK_DEMO", "1") == "1"
_loop: autopilot.Loop | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _loop
    conn = db.connect()
    db.init_db(conn)
    shl.ensure_loaded(conn)
    if not db.scalar(conn, "SELECT COUNT(*) FROM people"):
        from .. import seed
        seed.seed(conn)
    conn.close()
    if config.AUTOPILOT_ENABLED:
        _loop = autopilot.Loop()
        _loop.start()
    yield
    if _loop:
        _loop.stop_event.set()


app = FastAPI(title="Łącznik", version=__version__, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")


# ---------------------------------------------------------------- plumbing
def get_conn():
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


class LoginRequired(Exception):
    pass


@app.exception_handler(LoginRequired)
async def _login_redirect(request: Request, exc: LoginRequired):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"error": "login required"}, status_code=401)
    return RedirectResponse("/login", status_code=303)


def current_user(request: Request, conn=Depends(get_conn)) -> dict:
    token = request.cookies.get("lz_session")
    if not token:
        raise LoginRequired()
    pid = db.scalar(conn, "SELECT person_id FROM sessions WHERE token = ?", (token,))
    person = ppl.get_person(conn, pid) if pid else None
    if not person or not person["active"]:
        raise LoginRequired()
    person["is_ai"] = False
    return person


def supervisor_user(user: dict = Depends(current_user)) -> dict:
    """Two roles only: supervisor (full access) and volunteer."""
    if user["role"] != "supervisor":
        raise HTTPException(403, t("err_forbidden", user["ui_lang"]))
    return user


def render(request: Request, name: str, ctx: dict, user: dict | None = None, conn=None) -> HTMLResponse:
    lang = (user or {}).get("ui_lang") or request.cookies.get("lz_lang") or config.DEFAULT_LANG
    base: dict[str, Any] = {
        "request": request, "user": user, "lang": lang, "_": partial(t, lang=lang), "LANGS": LANG_NAMES,
        "flash": unquote(request.cookies.get("lz_flash", "")), "flash_kind": request.cookies.get("lz_flash_kind", "ok"),
        "demo": DEMO, "version": __version__, "is_supervisor": ppl.is_supervisor(user) if user else False,
    }
    if user and conn is not None:
        base["unread"] = len(notify.unread(conn, user["id"]))
        base["ai"] = ai_status(conn)
        base["pending_count"] = db.scalar(conn, "SELECT COUNT(*) FROM proposals WHERE status = 'pending'") or 0
        if DEMO:
            base["switch_people"] = db.rows(conn, "SELECT id, full_name, role FROM people WHERE active = 1 "
                                                  "ORDER BY role, full_name")
    resp = templates.TemplateResponse(request, name, {**base, **ctx})
    if request.cookies.get("lz_flash"):
        resp.delete_cookie("lz_flash")
        resp.delete_cookie("lz_flash_kind")
    return resp


def back(request: Request, msg: str = "", kind: str = "ok", to: str | None = None) -> RedirectResponse:
    target = to or request.headers.get("referer") or "/"
    resp = RedirectResponse(target, status_code=303)
    if msg:
        resp.set_cookie("lz_flash", quote(msg[:300]), max_age=20)
        resp.set_cookie("lz_flash_kind", kind, max_age=20)
    return resp


def act(request: Request, fn, ok_msg: str = "✓", to: str | None = None) -> RedirectResponse:
    """Run a service call from a form; turn rule violations into a flash message."""
    try:
        fn()
    except ServiceError as e:
        return back(request, str(e), "err", to)
    return back(request, ok_msg, "ok", to)


def ai_status(conn) -> dict:
    llm.sync_cloud_switch(conn)
    forced = db.get_setting(conn, "ai_mode", "auto") == "rules"
    planner = llm.chain("planner")
    usable = [s for s in planner if llm._usable(s)]
    if forced or not usable:
        mode = "rules"
    else:
        mode = "local" if usable[0].local else "cloud"
    return {"mode": mode, "model": usable[0].label if usable and not forced else "-", "forced": forced,
            "cloud_off": llm.force_offline(),
            "autonomy": proposals.autonomy(conn), "verifiers": sum(1 for r in ("verifier_1",)
                                                                   if llm.available(r) and not forced)}


def _f(v: str | None) -> str | None:
    return v.strip() if v and v.strip() else None


# ---------------------------------------------------------------- auth
@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, conn=Depends(get_conn)):
    people = db.rows(conn, """SELECT p.id, p.full_name, p.role, tm.name AS team FROM people p
                              LEFT JOIN teams tm ON tm.id = p.team_id WHERE p.active = 1 ORDER BY p.role, p.full_name""")
    return render(request, "login.html", {"people": people})


@app.post("/login")
def login(request: Request, person_id: int = Form(...), pin: str = Form(...), lang: str = Form("pl"),
          conn=Depends(get_conn)):
    p = db.row(conn, "SELECT * FROM people WHERE id = ? AND active = 1", (person_id,))
    if not p or not db.check_pin(pin, p["pin_hash"]):
        return back(request, t("err_login", lang), "err", "/login")
    token = secrets.token_urlsafe(24)
    with db.tx(conn):
        db.insert(conn, "sessions", {"token": token, "person_id": p["id"]})
        if lang in config.LANGS:
            conn.execute("UPDATE people SET ui_lang = ? WHERE id = ?", (lang, p["id"]))
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie("lz_session", token, httponly=True, samesite="lax", max_age=7 * 24 * 3600)
    return resp


@app.post("/switch")
def switch_user(request: Request, person_id: int = Form(...), user=Depends(current_user), conn=Depends(get_conn)):
    """Demo role switcher (LACZNIK_DEMO=1): jump to another account without a PIN."""
    if not DEMO:
        raise HTTPException(403)
    if not db.scalar(conn, "SELECT id FROM people WHERE id = ? AND active = 1", (person_id,)):
        raise HTTPException(404)
    token = request.cookies.get("lz_session")
    with db.tx(conn):
        conn.execute("UPDATE sessions SET person_id = ? WHERE token = ?", (person_id, token))
    return RedirectResponse("/", status_code=303)


@app.get("/logout")
def logout(request: Request, conn=Depends(get_conn)):
    with db.tx(conn):
        conn.execute("DELETE FROM sessions WHERE token = ?", (request.cookies.get("lz_session", ""),))
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie("lz_session")
    return resp


@app.post("/lang")
def set_lang(request: Request, lang: str = Form(...), user=Depends(current_user), conn=Depends(get_conn)):
    if lang in config.LANGS:
        with db.tx(conn):
            conn.execute("UPDATE people SET ui_lang = ? WHERE id = ?", (lang, user["id"]))
    return back(request)


# ---------------------------------------------------------------- dashboard and "me"
def _me_ctx(conn, user: dict) -> dict:
    now = db.utcnow()
    shifts = db.rows(conn, """SELECT s.*, st.name AS site_name FROM shift_assignments a JOIN shifts s ON s.id = a.shift_id
                              LEFT JOIN sites st ON st.id = s.site_id WHERE a.person_id = ? AND a.status = 'assigned'
                              AND s.ends_at > ? ORDER BY s.starts_at""", (user["id"], db.ts(now)))
    open_s = db.row(conn, "SELECT * FROM work_sessions WHERE person_id = ? AND ends_at IS NULL", (user["id"],))
    team_sites = db.rows(conn, "SELECT * FROM sites WHERE team_id = ? AND status != 'closed'", (user["team_id"],)) \
        if user.get("team_id") else []
    return {"my_shifts": shifts, "on_duty": open_s, "my_tasks": prj.tasks(conn, assignee_id=user["id"], open_only=True),
            "my_fatigue": fat.fatigue(conn, user["id"]), "notifications": notify.recent(conn, user["id"], 8),
            "team_sites": team_sites, "skills": ppl.skills(conn), "my_skills": ppl.person_skills(conn, user["id"]),
            "trainings_open": [x for x in ppl.trainings(conn, upcoming_only=True)],
            "default_project_id": prj.default_project_id(conn)}


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request, project: str = "", user=Depends(current_user), conn=Depends(get_conn)):
    if not ppl.is_supervisor(user):
        return render(request, "me.html", _me_ctx(conn, user), user, conn)
    active = prj.projects(conn, "active")
    pid = int(project) if project.isdigit() and any(p["id"] == int(project) for p in active) else None
    shown = [p for p in active if pid is None or p["id"] == pid]
    shown_ids = {p["id"] for p in shown}
    sites = [s for s in prj.sites(conn, pid, open_only=True) if s["project_id"] in shown_ids]
    for s in sites:
        s["forecast"] = inv.forecast_site(conn, s["id"])[:3]
        s["generators"] = [a for a in inv.assets(conn, s["project_id"]) if a["location_kind"] == "site"
                           and a["location_id"] == s["id"] and a["fuel_now"] is not None]
    points = [{"name": s["name"], "project": s["project_name"], "lat": s["lat"], "lon": s["lon"],
               "occ": s["occupancy"], "cap": s["capacity"], "fill": s["fill_pct"], "project_id": s["project_id"]}
              for s in sites if s["lat"] is not None and s["lon"] is not None]
    alerts = situation.alerts(conn, pid)
    ctx = {"project": prj.project(conn, pid) if pid else None, "active_projects": active, "shown_projects": shown,
           "counts": situation.counts(conn, pid),
           "alerts": [{**a, "text": situation.render(a, user["ui_lang"])} for a in alerts], "sites": sites,
           "points": points, "board": fat.board(conn)[:5], "pending": proposals.listing(conn, status="pending", limit=6),
           "recent": logbook.entries(conn, pid, limit=10), "autopilot_last": db.get_setting(conn, "autopilot_last", "")}
    return render(request, "dashboard.html", ctx, user, conn)


@app.get("/me", response_class=HTMLResponse)
def me(request: Request, user=Depends(current_user), conn=Depends(get_conn)):
    return render(request, "me.html", _me_ctx(conn, user), user, conn)


@app.post("/me/checkin")
def me_checkin(request: Request, shift_id: int | None = Form(None), user=Depends(current_user),
               conn=Depends(get_conn)):
    return act(request, lambda: fat.check_in(conn, user["id"], user, shift_id))


@app.post("/me/checkout")
def me_checkout(request: Request, user=Depends(current_user), conn=Depends(get_conn)):
    return act(request, lambda: fat.check_out(conn, user["id"], user, reason="koniec dyżuru"))


@app.post("/me/fatigue")
def me_fatigue(request: Request, level: int = Form(...), user=Depends(current_user), conn=Depends(get_conn)):
    return act(request, lambda: ppl.set_self_fatigue(conn, user["id"], level, user))


@app.post("/me/status")
def me_status(request: Request, status: str = Form(...), user=Depends(current_user), conn=Depends(get_conn)):
    return act(request, lambda: ppl.set_status(conn, user["id"], status, user))


@app.post("/me/certificate")
def me_certificate(request: Request, name: str = Form(...), issuer: str = Form(""), number: str = Form(""),
                   expires_on: str = Form(""), skill_id: str = Form(""), user=Depends(current_user),
                   conn=Depends(get_conn)):
    return act(request, lambda: ppl.add_certificate(conn, user["id"], {
        "name": name, "issuer": issuer, "number": number, "expires_on": _f(expires_on), "skill_id": _f(skill_id)}, user),
               t("msg_cert_sent", user["ui_lang"]))


@app.post("/me/enroll/{training_id}")
def me_enroll(request: Request, training_id: int, user=Depends(current_user), conn=Depends(get_conn)):
    return act(request, lambda: ppl.enroll(conn, training_id, user["id"], user))


# ---------------------------------------------------------------- people
@app.get("/people", response_class=HTMLResponse)
def people_list(request: Request, role: str = "", skill: str = "", team: str = "", q: str = "",
                user=Depends(supervisor_user), conn=Depends(get_conn)):
    rows = ppl.list_people(conn, role=role or None, skill_code=skill or None, team_id=int(team) if team else None,
                           query=q or None)
    for p in rows:
        p["fatigue"] = fat.fatigue(conn, p["id"])
    return render(request, "people.html", {"people": rows, "skills": ppl.skills(conn), "teams": ppl.teams(conn),
                                           "f": {"role": role, "skill": skill, "team": team, "q": q},
                                           "certs": ppl.certificates(conn, status="pending")}, user, conn)


@app.get("/people/new", response_class=HTMLResponse)
def person_new(request: Request, user=Depends(supervisor_user), conn=Depends(get_conn)):
    return render(request, "person_form.html", {"person": None, "teams": ppl.teams(conn)}, user, conn)


@app.post("/people/new")
def person_create(request: Request, user=Depends(supervisor_user), conn=Depends(get_conn), full_name: str = Form(...),
                  role: str = Form("volunteer"), team_id: str = Form(""), phone: str = Form(""), email: str = Form(""),
                  address: str = Form(""), emergency_name: str = Form(""), emergency_phone: str = Form(""),
                  driving_license: str = Form(""), blood_type: str = Form(""), allergies: str = Form(""),
                  languages: str = Form("pl"), pin: str = Form("1234"), notes: str = Form("")):
    data = dict(full_name=full_name, role=role, team_id=_f(team_id), phone=phone, email=email, address=address,
                emergency_name=emergency_name, emergency_phone=emergency_phone, driving_license=driving_license,
                blood_type=blood_type, allergies=allergies, languages=languages, pin=pin, notes=notes)
    try:
        pid = ppl.create_person(conn, data, user)
    except ServiceError as e:
        return back(request, str(e), "err")
    return back(request, "✓", to=f"/people/{pid}")


@app.get("/people/{pid}", response_class=HTMLResponse)
def person_page(request: Request, pid: int, user=Depends(current_user), conn=Depends(get_conn)):
    if pid != user["id"] and not ppl.is_supervisor(user):
        raise HTTPException(403)
    p = ppl.get_person(conn, pid)
    if not p:
        raise HTTPException(404)
    sessions = db.rows(conn, "SELECT * FROM work_sessions WHERE person_id = ? ORDER BY starts_at DESC LIMIT 12", (pid,))
    enroll = db.rows(conn, """SELECT e.*, tr.title, tr.starts_at FROM training_enrollments e JOIN trainings tr
                              ON tr.id = e.training_id WHERE e.person_id = ? ORDER BY tr.starts_at DESC""", (pid,))
    shifts = db.rows(conn, """SELECT s.*, a.status AS a_status FROM shift_assignments a JOIN shifts s ON s.id = a.shift_id
                              WHERE a.person_id = ? ORDER BY s.starts_at DESC LIMIT 12""", (pid,))
    return render(request, "person.html", {
        "p": p, "pskills": ppl.person_skills(conn, pid), "certs": ppl.certificates(conn, pid), "fatigue": fat.fatigue(conn, pid),
        "sessions": sessions, "enroll": enroll, "shifts": shifts, "skills": ppl.skills(conn), "teams": ppl.teams(conn),
        "tasks": prj.tasks(conn, assignee_id=pid)}, user, conn)


@app.post("/people/{pid}/edit")
async def person_edit(request: Request, pid: int, user=Depends(current_user), conn=Depends(get_conn)):
    form = dict(await request.form())
    if "active" in form:
        form["active"] = 1 if form["active"] in ("1", "on") else 0
    return act(request, lambda: ppl.update_person(conn, pid, form, user))


@app.post("/people/{pid}/skill")
def person_grant(request: Request, pid: int, skill_id: int = Form(...), level: int = Form(1),
                 expires_at: str = Form(""), user=Depends(supervisor_user), conn=Depends(get_conn)):
    return act(request, lambda: ppl.grant_skill(conn, pid, skill_id, user, level=level,
                                                expires_at=(expires_at + " 23:59:59") if expires_at else None))


@app.post("/people/{pid}/skill/{skill_id}/revoke")
def person_revoke(request: Request, pid: int, skill_id: int, user=Depends(supervisor_user), conn=Depends(get_conn)):
    return act(request, lambda: ppl.revoke_skill(conn, pid, skill_id, user))


@app.post("/people/{pid}/certificate")
def person_cert(request: Request, pid: int, name: str = Form(...), issuer: str = Form(""), number: str = Form(""),
                issued_on: str = Form(""), expires_on: str = Form(""), skill_id: str = Form(""),
                user=Depends(current_user), conn=Depends(get_conn)):
    return act(request, lambda: ppl.add_certificate(conn, pid, {"name": name, "issuer": issuer, "number": number,
                                                                "issued_on": _f(issued_on), "expires_on": _f(expires_on),
                                                                "skill_id": _f(skill_id)}, user))


@app.post("/certificates/{cid}/verify")
def cert_verify(request: Request, cid: int, approve: int = Form(...), note: str = Form(""), user=Depends(supervisor_user),
                conn=Depends(get_conn)):
    return act(request, lambda: ppl.verify_certificate(conn, cid, bool(approve), user, note))


@app.post("/people/{pid}/checkin")
def staff_checkin(request: Request, pid: int, user=Depends(supervisor_user), conn=Depends(get_conn)):
    return act(request, lambda: fat.check_in(conn, pid, user))


@app.post("/people/{pid}/checkout")
def staff_checkout(request: Request, pid: int, user=Depends(supervisor_user), conn=Depends(get_conn)):
    return act(request, lambda: fat.check_out(conn, pid, user, reason="personel"))


# ---------------------------------------------------------------- organization
@app.get("/org", response_class=HTMLResponse)
def org_page(request: Request, user=Depends(current_user), conn=Depends(get_conn)):
    members = db.rows(conn, "SELECT id, full_name, role, team_id, status FROM people WHERE active = 1 ORDER BY full_name")
    return render(request, "org.html", {"orgs": ppl.org_tree(conn), "members": members,
                                        "people": [m for m in members if m["role"] == "supervisor"]}, user, conn)


@app.post("/org/team")
def org_team(request: Request, cluster_id: int = Form(...), name: str = Form(...), leader_id: str = Form(""),
             user=Depends(supervisor_user), conn=Depends(get_conn)):
    return act(request, lambda: ppl.create_team(conn, cluster_id, name, int(leader_id) if leader_id else None, user))


@app.post("/org/cluster")
def org_cluster(request: Request, org_id: int = Form(...), name: str = Form(...), sector: str = Form("other"),
                lead_id: str = Form(""), user=Depends(supervisor_user), conn=Depends(get_conn)):
    return act(request, lambda: ppl.create_cluster(conn, org_id, name, sector, int(lead_id) if lead_id else None, user))


# ---------------------------------------------------------------- trainings
@app.get("/trainings", response_class=HTMLResponse)
def trainings_page(request: Request, user=Depends(current_user), conn=Depends(get_conn)):
    staff = db.rows(conn, "SELECT id, full_name FROM people WHERE role = 'supervisor' AND active = 1 ORDER BY full_name")
    return render(request, "trainings.html", {"trainings": ppl.trainings(conn), "skills": ppl.skills(conn),
                                              "staff": staff}, user, conn)


@app.post("/trainings")
def training_create(request: Request, title: str = Form(...), skill_id: str = Form(""), skill_level: int = Form(1),
                    validity_days: str = Form(""), starts_at: str = Form(""), duration_h: float = Form(1),
                    location: str = Form(""), capacity: str = Form(""), instructor_id: str = Form(""),
                    description: str = Form(""), user=Depends(supervisor_user), conn=Depends(get_conn)):
    starts = db.ts(local_to_utc(starts_at)) if starts_at else None
    try:
        tid = ppl.create_training(conn, {"title": title, "skill_id": _f(skill_id), "skill_level": skill_level,
                                         "validity_days": _f(validity_days), "starts_at": starts, "duration_h": duration_h,
                                         "location": location, "capacity": _f(capacity),
                                         "instructor_id": _f(instructor_id), "description": description}, user)
    except ServiceError as e:
        return back(request, str(e), "err")
    return back(request, "✓", to=f"/trainings/{tid}")


@app.get("/trainings/{tid}", response_class=HTMLResponse)
def training_page(request: Request, tid: int, user=Depends(current_user), conn=Depends(get_conn)):
    tr = ppl.training(conn, tid)
    if not tr:
        raise HTTPException(404)
    enrolled = {e["person_id"] for e in tr["enrollments"]}
    others = [p for p in db.rows(conn, "SELECT id, full_name, role FROM people WHERE active = 1 ORDER BY full_name")
              if p["id"] not in enrolled]
    return render(request, "training.html", {"tr": tr, "others": others}, user, conn)


@app.post("/trainings/{tid}/enroll")
def training_enroll(request: Request, tid: int, person_id: int = Form(...), user=Depends(current_user),
                    conn=Depends(get_conn)):
    return act(request, lambda: ppl.enroll(conn, tid, person_id, user))


@app.post("/trainings/{tid}/result")
def training_result(request: Request, tid: int, person_id: int = Form(...), status: str = Form(...),
                    user=Depends(supervisor_user), conn=Depends(get_conn)):
    return act(request, lambda: ppl.mark_result(conn, tid, person_id, status, user))


@app.post("/trainings/{tid}/close")
def training_close(request: Request, tid: int, user=Depends(supervisor_user), conn=Depends(get_conn)):
    return act(request, lambda: ppl.close_training(conn, tid, user))


def local_to_utc(value: str):
    """'2026-12-06T10:00' entered in local time -> aware UTC datetime."""
    from datetime import datetime

    from ..i18n import tz
    dt = datetime.strptime(value[:16], "%Y-%m-%dT%H:%M")
    return dt.replace(tzinfo=tz())


# ---------------------------------------------------------------- projects, tasks, shifts
@app.get("/projects", response_class=HTMLResponse)
def projects_page(request: Request, user=Depends(current_user), conn=Depends(get_conn)):
    return render(request, "projects.html", {"projects": prj.projects(conn)}, user, conn)


@app.post("/projects")
def project_create(request: Request, name: str = Form(...), kind: str = Form("operation"), area: str = Form(""),
                   description: str = Form(""), user=Depends(supervisor_user), conn=Depends(get_conn)):
    try:
        pid = prj.create_project(conn, {"name": name, "kind": kind, "area": area, "description": description}, user)
    except ServiceError as e:
        return back(request, str(e), "err")
    return back(request, "✓", to=f"/projects/{pid}")


@app.get("/projects/{pid}", response_class=HTMLResponse)
def project_page(request: Request, pid: int, kind: str = "", user=Depends(current_user), conn=Depends(get_conn)):
    p = prj.project(conn, pid)
    if not p:
        raise HTTPException(404)
    tasks = prj.tasks(conn, pid)
    cands = {}
    if ppl.is_supervisor(user):
        for x in tasks:
            if x["status"] in ("open", "assigned"):
                cands[x["id"]] = prj.candidates_for_task(conn, x["id"], limit=6)
    entries = logbook.entries(conn, pid, kinds=[kind] if kind else None, limit=150, include_global=False)
    entries.reverse()
    all_sups = db.rows(conn, "SELECT id, full_name FROM people WHERE role = 'supervisor' AND active = 1 ORDER BY full_name")
    return render(request, "project.html", {
        "all_supervisors": all_sups, "p": p, "tasks": tasks, "cands": cands, "sites": prj.sites(conn, pid), "entries": entries, "kind": kind,
        "skills": ppl.skills(conn), "summary": rep.latest_summary(conn, pid, user["ui_lang"]),
        "teams": ppl.teams(conn)}, user, conn)


@app.post("/projects/{pid}/status")
def project_status(request: Request, pid: int, text: str = Form(...), level: str = Form("info"),
                   user=Depends(current_user), conn=Depends(get_conn)):
    return act(request, lambda: prj.add_status_update(conn, pid, text, user, level))


@app.post("/projects/{pid}/note")
def project_note(request: Request, pid: int, text: str = Form(...), channel: str = Form("note"),
                 user=Depends(current_user), conn=Depends(get_conn)):
    return act(request, lambda: prj.add_note(conn, pid, text, user, channel))


@app.post("/projects/{pid}/close")
def project_close(request: Request, pid: int, status: str = Form("closed"), user=Depends(supervisor_user),
                  conn=Depends(get_conn)):
    return act(request, lambda: prj.set_project_status(conn, pid, status, user))


@app.post("/projects/{pid}/tasks")
def task_create(request: Request, pid: int, title: str = Form(...), description: str = Form(""),
                severity: int = Form(3), people_affected: int = Form(0), vulnerable: str = Form(""),
                required_skill_id: str = Form(""), site_id: str = Form(""), language: str = Form(""),
                user=Depends(current_user), conn=Depends(get_conn)):
    return act(request, lambda: prj.create_task(conn, {
        "project_id": pid, "title": title, "description": description, "severity": severity,
        "people_affected": people_affected, "vulnerable": vulnerable, "required_skill_id": _f(required_skill_id),
        "site_id": _f(site_id), "language": _f(language)}, user))


@app.post("/tasks/{tid}/assign")
def task_assign(request: Request, tid: int, person_id: int = Form(...), force: str = Form(""), note: str = Form(""),
                user=Depends(supervisor_user), conn=Depends(get_conn)):
    return act(request, lambda: prj.assign_task(conn, tid, person_id, user, note=note, force=bool(force)))


@app.post("/tasks/{tid}/status")
def task_status(request: Request, tid: int, status: str = Form(...), note: str = Form(""),
                user=Depends(current_user), conn=Depends(get_conn)):
    return act(request, lambda: prj.set_task_status(conn, tid, status, user, note))


@app.get("/projects/{pid}/shifts", response_class=HTMLResponse)
def shifts_page(request: Request, pid: int, user=Depends(supervisor_user), conn=Depends(get_conn)):
    shifts = fat.shifts(conn, pid, hours_ahead=48, include_past_h=4)
    cands = {s["id"]: fat.candidates_for_shift(conn, s["id"], limit=8) for s in shifts}
    issues = fat.watch(conn)
    return render(request, "shifts.html", {"p": prj.project(conn, pid), "shifts": shifts, "cands": cands,
                                           "issues": issues, "sites": prj.sites(conn, pid, open_only=True),
                                           "skills": ppl.skills(conn), "board": fat.board(conn)}, user, conn)


@app.post("/projects/{pid}/shifts")
def shift_create(request: Request, pid: int, title: str = Form(...), starts_at: str = Form(...),
                 ends_at: str = Form(...), required_skill_id: str = Form(""), site_id: str = Form(""),
                 headcount: int = Form(1), language: str = Form(""), user=Depends(supervisor_user), conn=Depends(get_conn)):
    try:
        data = {"project_id": pid, "title": title, "starts_at": db.ts(local_to_utc(starts_at)),
                "ends_at": db.ts(local_to_utc(ends_at)), "required_skill_id": _f(required_skill_id),
                "site_id": _f(site_id), "headcount": headcount, "language": _f(language)}
    except ValueError:
        return back(request, t("err_bad_times", user["ui_lang"]), "err")
    return act(request, lambda: fat.create_shift(conn, data, user))


@app.post("/shifts/{sid}/assign")
def shift_assign(request: Request, sid: int, person_id: int = Form(...), force: str = Form(""),
                 reason: str = Form(""), user=Depends(supervisor_user), conn=Depends(get_conn)):
    return act(request, lambda: fat.assign(conn, sid, person_id, user, force=bool(force), reason=reason))


@app.post("/shifts/{sid}/unassign")
def shift_unassign(request: Request, sid: int, person_id: int = Form(...), reason: str = Form(""),
                   user=Depends(supervisor_user), conn=Depends(get_conn)):
    return act(request, lambda: fat.unassign(conn, sid, person_id, user, reason))


@app.post("/shifts/{sid}/swap")
def shift_swap(request: Request, sid: int, from_person_id: int = Form(...), to_person_id: int = Form(...),
               reason: str = Form(""), user=Depends(supervisor_user), conn=Depends(get_conn)):
    return act(request, lambda: fat.swap(conn, sid, from_person_id, to_person_id, user, reason))


# ---------------------------------------------------------------- sites and map
@app.get("/map", response_class=HTMLResponse)
def map_page(request: Request, user=Depends(current_user), conn=Depends(get_conn)):
    return render(request, "map.html", {"projects": prj.projects(conn, "active"), "teams": ppl.teams(conn),
                                        "voivodeships": shl.voivodeships(conn), "shelter_info": shl.info(conn),
                                        "items": inv.items(conn), "warehouses": inv.warehouses(conn),
                                        "staff": db.rows(conn, "SELECT id, full_name FROM people WHERE role = "
                                                               "'supervisor' AND active = 1 ORDER BY full_name")},
                  user, conn)


@app.post("/sites")
def site_create(request: Request, project_id: int = Form(...), shelter_id: str = Form(""), capacity: int = Form(...),
                name: str = Form(""), team_id: str = Form(""), manager_id: str = Form(""), power: str = Form("grid"),
                user=Depends(supervisor_user), conn=Depends(get_conn)):
    return act(request, lambda: prj.activate_shelter(conn, project_id, _f(shelter_id), user, capacity=capacity,
                                                     name=_f(name), team_id=int(team_id) if team_id else None,
                                                     manager_id=int(manager_id) if manager_id else None, power=power),
               to="/map")


@app.post("/sites/{sid}/occupancy")
def site_occupancy(request: Request, sid: int, occupancy: int = Form(...), vulnerable: str = Form(""),
                   note: str = Form(""), user=Depends(current_user), conn=Depends(get_conn)):
    return act(request, lambda: prj.record_occupancy(conn, sid, occupancy, user,
                                                     vulnerable=int(vulnerable) if vulnerable != "" else None, note=note))


@app.post("/sites/{sid}/update")
def site_update(request: Request, sid: int, capacity: str = Form(""), team_id: str = Form(""), status: str = Form(""),
                power: str = Form(""), user=Depends(supervisor_user), conn=Depends(get_conn)):
    data = {k: v for k, v in {"capacity": _f(capacity), "team_id": _f(team_id), "status": _f(status),
                              "power": _f(power)}.items() if v is not None}
    return act(request, lambda: prj.update_site(conn, sid, data, user))


# ---------------------------------------------------------------- logistics
@app.get("/logistics", response_class=HTMLResponse)
def logistics_page(request: Request, item: int | None = None, user=Depends(current_user), conn=Depends(get_conn)):
    pid = prj.default_project_id(conn)
    whs = inv.warehouses(conn)
    for w in whs:
        w["stock"] = inv.stock_summary(conn, "warehouse", w["id"])
    sites = prj.sites(conn, pid, open_only=True)
    for s in sites:
        s["stock"] = inv.stock_summary(conn, "site", s["id"])
        s["forecast"] = inv.forecast_site(conn, s["id"])
    alloc = None
    items = inv.items(conn)
    if item and whs:
        alloc = inv.allocation_plan(conn, item, whs[0]["id"])
    return render(request, "logistics.html", {
        "warehouses": whs, "sites": sites, "items": items, "expiring": inv.expiring(conn, 14),
        "reservations": inv.reservations(conn), "assets": inv.assets(conn), "alloc": alloc, "teams": ppl.teams(conn),
        "project_id": pid}, user, conn)


def _loc(value: str) -> tuple[str, int]:
    kind, _, lid = value.partition(":")
    if kind not in ("warehouse", "site") or not lid.isdigit():
        raise ServiceError("bad location")
    return kind, int(lid)


@app.post("/logistics/receive")
def stock_receive(request: Request, item_id: int = Form(...), location: str = Form(...), qty: float = Form(...),
                  expires_on: str = Form(""), lot_code: str = Form(""), user=Depends(supervisor_user), conn=Depends(get_conn)):
    return act(request, lambda: inv.receive(conn, item_id, *_loc(location), qty, user, expires_on=_f(expires_on),
                                            lot_code=_f(lot_code), project_id=prj.default_project_id(conn)))


@app.post("/logistics/transfer")
def stock_transfer(request: Request, item_id: int = Form(...), src: str = Form(...), dst: str = Form(...),
                   qty: float = Form(...), user=Depends(supervisor_user), conn=Depends(get_conn)):
    return act(request, lambda: inv.transfer(conn, item_id, qty, *_loc(src), *_loc(dst), user,
                                             project_id=prj.default_project_id(conn)))


@app.post("/logistics/consume")
def stock_consume(request: Request, item_id: int = Form(...), site_id: int = Form(...), qty: float = Form(...),
                  note: str = Form(""), user=Depends(current_user), conn=Depends(get_conn)):
    return act(request, lambda: inv.consume(conn, item_id, site_id, qty, user, note))


@app.post("/logistics/reserve")
def stock_reserve(request: Request, item_id: int = Form(...), qty: float = Form(...), warehouse_id: int = Form(...),
                  site_id: int = Form(...), priority: int = Form(3), user=Depends(supervisor_user), conn=Depends(get_conn)):
    return act(request, lambda: inv.create_reservation(conn, item_id, qty, warehouse_id, user, site_id=site_id,
                                                       priority=priority))


@app.post("/reservations/{rid}/fulfill")
def res_fulfill(request: Request, rid: int, user=Depends(supervisor_user), conn=Depends(get_conn)):
    return act(request, lambda: inv.fulfill_reservation(conn, rid, user))


@app.post("/reservations/{rid}/cancel")
def res_cancel(request: Request, rid: int, user=Depends(supervisor_user), conn=Depends(get_conn)):
    return act(request, lambda: inv.cancel_reservation(conn, rid, user))


@app.post("/lots/{lot_id}/dispose")
def lot_dispose(request: Request, lot_id: int, user=Depends(supervisor_user), conn=Depends(get_conn)):
    return act(request, lambda: inv.dispose_lot(conn, lot_id, user))


@app.post("/assets/{aid}/move")
def asset_move(request: Request, aid: int, location: str = Form(...), status: str = Form(""),
               team_id: str = Form(""), user=Depends(supervisor_user), conn=Depends(get_conn)):
    return act(request, lambda: inv.move_asset(conn, aid, *_loc(location), user, status=_f(status),
                                               project_id=prj.default_project_id(conn),
                                               team_id=int(team_id) if team_id else None))


@app.post("/assets/{aid}/refuel")
def asset_refuel(request: Request, aid: int, liters: float = Form(...), src: str = Form(...),
                 user=Depends(supervisor_user), conn=Depends(get_conn)):
    return act(request, lambda: inv.refuel(conn, aid, liters, *_loc(src), user))


# ---------------------------------------------------------------- AI: assistant, approvals, autopilot
_runs: dict[str, dict] = {}
_runs_lock = threading.Lock()


@app.get("/assistant", response_class=HTMLResponse)
def assistant_page(request: Request, user=Depends(current_user), conn=Depends(get_conn)):
    history = pipeline.history(conn, f"web-{user['id']}", limit=20)
    sp = db.get_setting(conn, f"session_project:web-{user['id']}", "")
    active = prj.projects(conn, "active")
    current = int(sp) if sp.isdigit() and any(p["id"] == int(sp) for p in active) else prj.default_project_id(conn)
    return render(request, "assistant.html", {"history": history, "projects": active, "current_project": current,
                                              "pending": _chat_pending(conn, user)}, user, conn)


def _chat_pending(conn, user: dict) -> list[dict]:
    """Steps from this user's chat that still wait for a decision (so the cards survive page changes)."""
    if not ppl.is_supervisor(user):
        return []
    rows = db.rows(conn, """SELECT p.id FROM proposals p JOIN ai_runs r ON r.run_id = p.run_id
                            WHERE r.session_id = ? AND p.status = 'pending' ORDER BY p.id DESC LIMIT 20""",
                   (f"web-{user['id']}",))
    return [pipeline.brief(proposals.get(conn, r["id"])) for r in reversed(rows)]


@app.get("/api/assistant/history")
def api_assistant_history(user=Depends(current_user), conn=Depends(get_conn)):
    """Recent messages of this user's chat and what still waits for a decision, shown when the floating
    assistant opens on any page."""
    return {"messages": pipeline.history(conn, f"web-{user['id']}", limit=12), "pending": _chat_pending(conn, user)}


@app.post("/api/proposals/{pid}/{decision}")
def api_proposal_decide(pid: int, decision: str, user=Depends(supervisor_user), conn=Depends(get_conn)):
    """Approve / reject from a chat card without reloading the page; the other cards stay where they are."""
    if decision not in ("approve", "reject"):
        return JSONResponse({"error": "bad decision"}, status_code=400)
    try:
        return pipeline.decide_from_ui(conn, pid, decision == "approve", user, user["ui_lang"])
    except ServiceError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@app.post("/assistant/project")
def assistant_project(request: Request, project_id: int = Form(...), user=Depends(current_user), conn=Depends(get_conn)):
    """Which incident (project) the assistant works on in this user's chat."""
    with db.tx(conn):
        db.set_setting(conn, f"session_project:web-{user['id']}", str(project_id))
    return back(request)


@app.post("/projects/{pid}/supervisors")
def project_add_supervisor(request: Request, pid: int, person_id: int = Form(...), user=Depends(supervisor_user),
                           conn=Depends(get_conn)):
    return act(request, lambda: prj.add_supervisor(conn, pid, person_id, user))


@app.post("/projects/{pid}/supervisors/{person_id}/remove")
def project_remove_supervisor(request: Request, pid: int, person_id: int, user=Depends(supervisor_user),
                              conn=Depends(get_conn)):
    return act(request, lambda: prj.remove_supervisor(conn, pid, person_id, user))


@app.post("/autopilot/toggle")
def autopilot_toggle(request: Request, user=Depends(supervisor_user), conn=Depends(get_conn)):
    """Header switch: autopilot (autonomy auto) <-> manual (every AI action waits for a supervisor)."""
    new = "manual" if proposals.autonomy(conn) != "manual" else "auto"
    with db.tx(conn):
        db.set_setting(conn, "autonomy", new)
        db.set_setting(conn, "autopilot", "on")
    logbook.add(conn, "system", t("log_autonomy", "pl", mode=t("aut_" + new, "pl")), actor_id=user["id"],
                actor_label=user["full_name"])
    return back(request, t("msg_autonomy", user["ui_lang"], mode=t("aut_" + new, user["ui_lang"])))


@app.post("/api/assistant")
async def api_assistant(request: Request, user=Depends(current_user)):
    body = await request.json()
    message = str(body.get("message", "")).strip()[:4000]
    if not message:
        return JSONResponse({"error": "empty"}, status_code=400)
    rid = uuid.uuid4().hex[:12]
    state = {"events": [], "done": False, "result": None, "owner": user["id"], "created": time.time()}
    with _runs_lock:
        for k in [k for k, v in _runs.items() if time.time() - v["created"] > 3600]:
            _runs.pop(k, None)
        _runs[rid] = state

    def work() -> None:
        conn = db.connect()
        try:
            state["result"] = pipeline.run(conn, message, user, lang=user["ui_lang"], source="chat",
                                         session_id=f"web-{user['id']}", on_event=state["events"].append)
        except Exception as e:
            log.exception("assistant run failed")
            state["result"] = {"answer": f"⚠ {e}", "proposals": [], "mode": "error"}
        finally:
            state["done"] = True
            conn.close()
    threading.Thread(target=work, daemon=True).start()
    return {"run_id": rid}


@app.post("/api/assistant/voice")
def api_assistant_voice(audio: UploadFile = File(...), user=Depends(current_user), conn=Depends(get_conn)):
    """Speech to text for the chat box: cloud → local whisper → voice note in the log (nothing is lost)."""
    data = audio.file.read(speech.MAX_BYTES + 1)
    fmt = (audio.filename or "audio.wav").rsplit(".", 1)[-1].lower()[:5] or "wav"
    sp = db.get_setting(conn, f"session_project:web-{user['id']}", "")
    project_id = int(sp) if sp.isdigit() else prj.default_project_id(conn)
    try:
        res = speech.transcribe(conn, data, user, project_id=project_id, fmt=fmt)
    except speech.STTError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return res


@app.get("/voice/{name}")
def voice_note(name: str, user=Depends(supervisor_user)):
    path = speech.voice_path(name)
    if not path:
        raise HTTPException(404)
    return FileResponse(path, media_type=speech.AUDIO_TYPES.get(path.suffix.lstrip("."), "audio/wav"))


@app.get("/api/assistant/{rid}")
def api_assistant_poll(rid: str, after: int = 0, user=Depends(current_user)):
    state = _runs.get(rid)
    if not state or state["owner"] != user["id"]:
        return JSONResponse({"error": "unknown run"}, status_code=404)
    events = state["events"][after:]
    return {"events": events, "next": after + len(events), "done": state["done"],
            "result": state["result"] if state["done"] else None}


@app.get("/approvals", response_class=HTMLResponse)
def approvals_page(request: Request, user=Depends(supervisor_user), conn=Depends(get_conn)):
    plans = proposals.pending_plans(conn)
    return render(request, "approvals.html", {"plans": plans,
                                              "pending_total": sum(len(g["items"]) for g in plans),
                                              "history": [p for p in proposals.listing(conn, limit=60)
                                                          if p["status"] != "pending"]}, user, conn)


@app.post("/plans/{run_id}/approve")
def plan_approve(request: Request, run_id: str, ids: list[int] = Form(default=[]), user=Depends(supervisor_user),
                 conn=Depends(get_conn)):
    """One decision for a whole request: ticked steps run (each guarded again), unticked ones are rejected."""
    lang = user["ui_lang"]
    waiting = [p["id"] for p in proposals.listing(conn, status="pending", run_id=run_id, limit=300)]
    chosen = [i for i in ids if i in waiting]
    if not chosen:
        return back(request, t("msg_plan_none", lang), "err")
    res = proposals.approve_many(conn, chosen, user, lang)
    skipped = [i for i in waiting if i not in chosen]
    for i in skipped:
        proposals.reject(conn, i, user, t("btn_reject", lang) + " (plan)", lang)
    ok = sum(1 for r in res if r.get("status") == "executed")
    bad = [f"#{r['id']}: {r.get('error') or '; '.join(r.get('guard_list') or []) or r['status']}"
           for r in res if r.get("status") != "executed"]
    msg = t("msg_plan_done", lang, ok=ok, n=len(res), extra=(" " + "; ".join(bad)) if bad else "")
    if skipped:
        msg += " " + t("msg_plan_rejected", lang, n=len(skipped))
    return back(request, msg, "ok" if not bad else "err")


@app.post("/plans/{run_id}/reject")
def plan_reject(request: Request, run_id: str, user=Depends(supervisor_user), conn=Depends(get_conn)):
    n = proposals.reject_plan(conn, run_id, user, t("btn_reject_plan", user["ui_lang"]), user["ui_lang"])
    return back(request, t("msg_plan_rejected", user["ui_lang"], n=n))


@app.get("/ai/runs", response_class=HTMLResponse)
def ai_runs_page(request: Request, user=Depends(supervisor_user), conn=Depends(get_conn)):
    return render(request, "ai_runs.html", {"runs": trace.listing(conn)}, user, conn)


@app.get("/ai/runs/{run_id}.json")
def ai_run_json(run_id: str, user=Depends(supervisor_user), conn=Depends(get_conn)):
    data = trace.export(conn, run_id)
    if not data:
        return JSONResponse({"error": "unknown run"}, status_code=404)
    return JSONResponse(data, headers={"Content-Disposition": f'attachment; filename="ai-run-{run_id}.json"'})


@app.get("/ai/runs/{run_id}", response_class=HTMLResponse)
def ai_run_page(request: Request, run_id: str, user=Depends(supervisor_user), conn=Depends(get_conn)):
    run = trace.get_run(conn, run_id)
    if not run:
        return HTMLResponse("unknown run", status_code=404)
    props = sorted(proposals.listing(conn, run_id=run_id, limit=200), key=lambda p: p["id"])
    return render(request, "ai_run.html", {"run": run, "props": props}, user, conn)


@app.post("/proposals/{pid}/approve")
def proposal_approve(request: Request, pid: int, user=Depends(supervisor_user), conn=Depends(get_conn)):
    def go() -> None:
        p = proposals.approve(conn, pid, user, user["ui_lang"])
        if p["status"] != "executed":
            raise ServiceError(f"#{pid}: {p['status']} — {'; '.join(p['guard_list']) or (p['result'] or '')}")
    return act(request, go)


@app.post("/proposals/{pid}/reject")
def proposal_reject(request: Request, pid: int, reason: str = Form(""), user=Depends(supervisor_user),
                    conn=Depends(get_conn)):
    return act(request, lambda: proposals.reject(conn, pid, user, reason, user["ui_lang"]))


@app.post("/autopilot/run")
def autopilot_run(request: Request, user=Depends(supervisor_user), conn=Depends(get_conn)):
    res = autopilot.cycle(conn, force=True)
    return back(request, t("msg_autopilot", user["ui_lang"], res=", ".join(f"{k}: {v}" for k, v in res.items())))


# ---------------------------------------------------------------- reports
@app.post("/projects/{pid}/summary")
def project_summary(request: Request, pid: int, user=Depends(current_user), conn=Depends(get_conn)):
    s = reporter.generate(conn, pid, user["ui_lang"])
    return back(request, t("msg_summary", user["ui_lang"], method=s["method"], n=len(s["sentences"])))


def _report_data(conn, pid: int, lang: str, fresh: bool) -> dict:
    summary = None if fresh else rep.latest_summary(conn, pid, lang)
    if summary is None:
        summary = reporter.generate(conn, pid, lang)
    return rep.collect(conn, pid, lang, {"sentences": summary["sentences"], "method": summary["method"]})


@app.get("/projects/{pid}/report.pdf")
def report_pdf(pid: int, fresh: int = 0, user=Depends(current_user), conn=Depends(get_conn)):
    data = _report_data(conn, pid, user["ui_lang"], bool(fresh))
    name = f"raport-projekt-{pid}-{db.utcnow().strftime('%Y%m%d-%H%M')}.pdf"
    return Response(rep.pdf(data), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/projects/{pid}/report.zip")
def report_zip(pid: int, fresh: int = 0, user=Depends(current_user), conn=Depends(get_conn)):
    data = _report_data(conn, pid, user["ui_lang"], bool(fresh))
    name = f"raport-projekt-{pid}-{db.utcnow().strftime('%Y%m%d-%H%M')}-csv.zip"
    return Response(rep.csv_zip(data), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ---------------------------------------------------------------- log, notifications, settings
@app.get("/log", response_class=HTMLResponse)
def log_page(request: Request, kind: str = "", user=Depends(supervisor_user), conn=Depends(get_conn)):
    entries = logbook.entries(conn, kinds=[kind] if kind else None, limit=300)
    entries.reverse()
    return render(request, "log.html", {"entries": entries, "chain": logbook.verify_chain(conn), "kind": kind,
                                        "kinds": logbook.KINDS}, user, conn)


@app.get("/notifications", response_class=HTMLResponse)
def notifications_page(request: Request, user=Depends(current_user), conn=Depends(get_conn)):
    items = notify.recent(conn, user["id"], 80)
    resp = render(request, "notifications.html", {"items": items}, user, conn)
    notify.mark_read(conn, user["id"])
    return resp


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, doctor: int = 0, user=Depends(supervisor_user), conn=Depends(get_conn)):
    return render(request, "settings.html", {
        "llm": llm.status(), "doctor": llm.doctor() if doctor else None, "autonomy": proposals.autonomy(conn),
        "ai_mode": db.get_setting(conn, "ai_mode", "auto"), "autopilot": db.get_setting(conn, "autopilot", "on"),
        "autopilot_last": db.get_setting(conn, "autopilot_last", ""), "shelters": shl.info(conn),
        "stt": speech.status(conn),
        "chain": logbook.verify_chain(conn), "backups": sorted(config.BACKUP_DIR.glob("*.db"))[-5:]
        if config.BACKUP_DIR.exists() else [], "interval": config.AUTOPILOT_INTERVAL_S,
        "lan": [f"http://{ip}:{config.PORT}" for ip in _lan_ips()]}, user, conn)


@app.post("/settings")
def settings_save(request: Request, autonomy: str = Form(...), ai_mode: str = Form("auto"),
                  autopilot_on: str = Form("off"), user=Depends(supervisor_user), conn=Depends(get_conn)):
    if autonomy not in proposals.RISK_ALLOWED or ai_mode not in ("auto", "rules"):
        return back(request, "bad value", "err")
    with db.tx(conn):
        db.set_setting(conn, "autonomy", autonomy)
        db.set_setting(conn, "ai_mode", ai_mode)
        db.set_setting(conn, "autopilot", "on" if autopilot_on == "on" else "off")
    logbook.add(conn, "system", f"Ustawienia: autonomia={autonomy}, tryb AI={ai_mode}, autopilot={autopilot_on}.",
                actor_id=user["id"], actor_label=user["full_name"])
    return back(request, "✓")


@app.post("/settings/offline")
def settings_offline(request: Request, on: int = Form(...), user=Depends(supervisor_user), conn=Depends(get_conn)):
    """Big demo switch: cut the cloud (local models on Ollama still answer; without them, rule mode) or restore it."""
    with db.tx(conn):
        db.set_setting(conn, "cloud_off", "1" if on else "0")
        if not on and db.get_setting(conn, "ai_mode", "auto") == "rules":
            db.set_setting(conn, "ai_mode", "auto")
    llm.set_force_offline(bool(on))
    logbook.add(conn, "system", "Symulacja awarii łączności: modele chmurowe wyłączone." if on else
                "Łączność przywrócona: modele chmurowe włączone.", actor_id=user["id"], actor_label=user["full_name"])
    return back(request, t("msg_offline_on" if on else "msg_offline_off", user["ui_lang"]))


@app.post("/settings/shelters")
def settings_shelters(request: Request, user=Depends(supervisor_user), conn=Depends(get_conn)):
    try:
        res = shl.fetch_official(conn)
    except Exception as e:
        return back(request, f"PSP: {e}", "err")
    return back(request, f"PSP: {res['count']} ({res['source']})")


@app.post("/settings/backup")
def settings_backup(request: Request, user=Depends(supervisor_user), conn=Depends(get_conn)):
    path = db.backup(conn, "manual")
    return back(request, f"Backup: {path.name}")


# ---------------------------------------------------------------- JSON API
@app.get("/api/notifications")
def api_notifications(user=Depends(current_user), conn=Depends(get_conn)):
    items = notify.unread(conn, user["id"], 10)
    return {"unread": len(notify.unread(conn, user["id"], 99)),
            "items": [{"id": n["id"], "title": n["title"], "body": n["body"], "level": n["level"], "link": n["link"],
                       "time": local(n["ts"], "%H:%M")} for n in items]}


@app.post("/api/notifications/read")
async def api_notifications_read(request: Request, user=Depends(current_user), conn=Depends(get_conn)):
    body = await request.json()
    notify.mark_read(conn, user["id"], body.get("ids"))
    return {"ok": True}


@app.get("/api/status")
def api_status(user=Depends(current_user), conn=Depends(get_conn)):
    return {**ai_status(conn), "pending": db.scalar(conn, "SELECT COUNT(*) FROM proposals WHERE status = 'pending'")}


@app.get("/api/shelters")
def api_shelters(south: float, west: float, north: float, east: float, zoom: int = 6, availability: str = "",
                 q: str = "", voivodeship: str = "", user=Depends(current_user), conn=Depends(get_conn)):
    return shl.query_bbox(conn, south, west, north, east, zoom, availability or None, q or None, voivodeship or None)


@app.get("/api/shelters/{sid}")
def api_shelter(sid: str, user=Depends(current_user), conn=Depends(get_conn)):
    sh = shl.get(conn, sid)
    if not sh:
        raise HTTPException(404)
    return sh


@app.get("/api/sites")
def api_sites(user=Depends(current_user), conn=Depends(get_conn)):
    pid = prj.default_project_id(conn)
    sites = prj.sites(conn, None, open_only=True)
    for s in sites:
        s["forecast"] = inv.forecast_site(conn, s["id"])
        s["history"] = prj.occupancy_history(conn, s["id"], 5)
    return {"project_id": pid, "sites": sites, "warehouses": inv.warehouses(conn)}


@app.get("/api/poland.geojson")
def api_poland():
    return Response((config.ASSETS_DIR / "poland_voivodeships.geojson").read_bytes(), media_type="application/geo+json")


@app.get("/api/qr.svg")
def api_qr(url: str = ""):
    import segno

    target = url or (f"http://{_lan_ips()[0]}:{config.PORT}/login" if _lan_ips() else f"http://127.0.0.1:{config.PORT}")
    buf = io.BytesIO()
    segno.make(target, error="m").save(buf, kind="svg", scale=5, border=2, dark="#0f1d33")
    return Response(buf.getvalue(), media_type="image/svg+xml")


@app.get("/healthz")
def healthz(conn=Depends(get_conn)):
    return {"ok": True, "people": db.scalar(conn, "SELECT COUNT(*) FROM people"), "version": __version__}
