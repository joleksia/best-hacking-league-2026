"""Demo data: winter blackout in Warsaw-Mokotów (fictional scenario, synthetic people).

The history is written as a time-ordered list of events, each executed through the
normal services with the clock frozen at that moment, so log ids grow with time and
the hash chain is valid. Everything is relative to "now", so the demo is always fresh.

The scenario is built to contain, at seed time:
- a volunteer (Anna) assigned to tonight's medical shift who would break the 24 h limit
  -> rested, first-aid-certified, Ukrainian-speaking replacement available (Ołeh)
- a generator operator (Michał) whose next shift would exceed continuous-work limits
- drinking water at shelter A below 12 h, no reservation yet
- an infant formula lot expiring in 4 days, an expired ration lot at shelter A
- a generator with under 6 h of fuel, an urgent unassigned water-delivery task
- a pending first-aid certificate to verify and a first-aid training tomorrow
All people, phone numbers and addresses of people are invented. Shelter sites are real
PSP refuge points (public data) when the PSP table is loaded.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Callable

from . import config, db, logbook
from .services import inventory as inv
from .services import people as ppl
from .services import projects as prj
from .services import shelters as shl

DEMO_PIN = "1234"
CENTER = (52.1935, 21.0345)  # Mokotów

SKILLS = [
    ("first_aid", "Pierwsza pomoc", "medical"), ("driving_b", "Prawo jazdy kat. B", "transport"),
    ("driving_c", "Prawo jazdy kat. C", "transport"), ("generator", "Obsługa agregatu prądotwórczego", "technical"),
    ("psych", "Wsparcie psychologiczne", "care"), ("sandbags", "Umacnianie wałów, worki z piaskiem", "field"),
    ("digging", "Kopanie, prace ziemne", "field"),
    ("radio", "Łączność radiowa", "comms"), ("interpreter_uk", "Tłumaczenie PL–UA", "care"),
    ("interpreter_en", "Tłumaczenie PL–EN", "care"), ("interpreter_ru", "Tłumaczenie PL–RU", "care"),
    ("interpreter_de", "Tłumaczenie PL–DE", "care"),
    ("cooking", "Żywienie zbiorowe", "care"), ("registration", "Rejestracja osób w schronieniu", "care"),
]

# name, role, team key, languages, driving, blood, allergies, skills {code: level}
PEOPLE = [
    ("Ewa Zielińska", "supervisor", None, "pl,en", "B", "A Rh+", "", {"radio": 2}),
    ("Tomasz Wójcik", "supervisor", "shelter_a", "pl,en", "B", "0 Rh+", "", {"first_aid": 2, "registration": 2}),
    ("Agnieszka Lewandowska", "supervisor", "shelter_b", "pl,ru", "B", "B Rh-", "orzechy", {"registration": 2, "psych": 1}),
    ("Piotr Kamiński", "supervisor", "logistics", "pl,en", "B,C", "A Rh-", "", {"driving_c": 2, "generator": 2}),
    ("Maria Dąbrowska", "supervisor", "medical", "pl,en,de", "B", "0 Rh-", "penicylina", {"first_aid": 3, "psych": 2}),
    ("Oksana Melnyk", "supervisor", "shelter_b", "pl,uk,ru", "", "AB Rh+", "", {"interpreter_uk": 3, "psych": 1}),
    ("Anna Kowalska", "volunteer", "shelter_a", "pl,en", "B", "A Rh+", "", {"first_aid": 1, "registration": 1}),
    ("Ołeh Kowalenko", "volunteer", "medical", "uk,ru,pl", "B", "0 Rh+", "", {"driving_b": 2}),
    ("Kacper Mazur", "volunteer", "transport", "pl", "B", "B Rh+", "", {"driving_b": 2, "sandbags": 2}),
    ("Zofia Krawczyk", "volunteer", "shelter_a", "pl,en", "", "A Rh+", "laktoza", {"cooking": 2, "registration": 2}),
    ("Michał Piotrowski", "volunteer", "logistics", "pl", "B", "0 Rh+", "", {"radio": 1}),
    ("Natalia Grabowska", "volunteer", "medical", "pl,en", "", "A Rh-", "", {"psych": 1}),
    ("Jan Pawlak", "volunteer", "transport", "pl", "B,C", "B Rh+", "", {"driving_c": 2, "sandbags": 2}),
    ("Iryna Bondarenko", "volunteer", "shelter_b", "uk,ru,pl", "", "A Rh+", "", {"interpreter_uk": 3, "registration": 1}),
    ("Wiktor Michalski", "volunteer", "logistics", "pl,en", "B", "0 Rh+", "", {"radio": 2}),
    ("Julia Adamczyk", "volunteer", "medical", "pl,en,de", "B", "AB Rh-", "", {}),
    ("Bartosz Nowicki", "volunteer", "transport", "pl", "B", "A Rh+", "", {"sandbags": 1}),
    ("Karolina Wieczorek", "volunteer", "shelter_b", "pl", "", "0 Rh+", "gluten", {"cooking": 2}),
    ("Dmytro Shevchenko", "volunteer", "transport", "uk,pl", "B", "B Rh+", "", {"driving_b": 2, "sandbags": 2}),
    ("Aleksandra Jabłońska", "volunteer", "shelter_a", "pl,en", "", "A Rh+", "", {"registration": 2, "psych": 1}),
    ("Paweł Zając", "volunteer", "medical", "pl", "B", "0 Rh-", "", {"first_aid": 1, "driving_b": 1}),
    ("Magdalena Król", "volunteer", "shelter_b", "pl", "", "A Rh+", "", {"cooking": 1, "registration": 1}),
    ("Sergiusz Wróbel", "volunteer", "logistics", "pl,ru", "B", "B Rh-", "", {"radio": 2}),
    ("Helena Majewska", "volunteer", "shelter_a", "pl", "", "0 Rh+", "", {}),
]

ITEMS = [  # name, category, unit, priority class, per person per day, vulnerable only
    ("Woda pitna", "water", "L", 1, 3.0, 0),
    ("Racje żywnościowe (1 os./doba)", "food", "rac.", 2, 1.0, 0),
    ("Mleko modyfikowane", "food", "op.", 1, None, 0),
    ("Koce termiczne", "shelter", "szt.", 2, None, 0),
    ("Koce wełniane", "shelter", "szt.", 2, None, 0),
    ("Olej napędowy", "fuel", "L", 1, None, 0),
    ("Zestawy higieniczne", "hygiene", "szt.", 3, None, 0),
    ("Apteczki", "medical", "szt.", 1, None, 0),
    ("Baterie AA", "equipment", "szt.", 3, None, 0),
    ("Pieluchy", "hygiene", "szt.", 2, None, 0),
]


def _phone(i: int) -> str:
    return f"+48 600 {100 + i:03d} {200 + 7 * i:03d}"


def seed(conn: sqlite3.Connection, now: datetime | None = None) -> dict:
    """Create the demo database content. The database must be empty."""
    if db.scalar(conn, "SELECT COUNT(*) FROM people"):
        raise RuntimeError("database is not empty; use `python -m lacznik reset` first")
    shl.ensure_loaded(conn)
    now = (now or db.utcnow()).replace(second=0, microsecond=0)
    H = now.replace(minute=0)  # current full hour; every scenario time is relative to it

    def at(hours: float) -> datetime:
        return H + timedelta(hours=hours)

    ids: dict[str, int] = {}
    events: list[tuple[datetime, Callable[[], None]]] = []

    # ------------------------------------------------------------ static structure (before the crisis)
    with db.frozen_time(at(-24 * 30)):
        with db.tx(conn):
            db.set_setting(conn, "autonomy", "auto")
            root = db.insert(conn, "organizations", {"name": "Miejskie Centrum Zarządzania Kryzysowego (demo)",
                                                     "kind": "municipality"})
            org = db.insert(conn, "organizations", {"name": "Sztab Kryzysowy Mokotów (demo)", "kind": "staff",
                                                    "parent_id": root})
            db.insert(conn, "organizations", {"name": "OSP Sadyba (demo)", "kind": "fire_brigade", "parent_id": root})
            ids["org"] = org
            clusters = {
                "shelter": db.insert(conn, "clusters", {"org_id": org, "name": "Schronienie i opieka", "sector": "shelter"}),
                "health": db.insert(conn, "clusters", {"org_id": org, "name": "Zdrowie", "sector": "health"}),
                "logistics": db.insert(conn, "clusters", {"org_id": org, "name": "Logistyka", "sector": "logistics"}),
            }
            teams = {
                "shelter_a": db.insert(conn, "teams", {"cluster_id": clusters["shelter"], "name": "Zespół Schron A"}),
                "shelter_b": db.insert(conn, "teams", {"cluster_id": clusters["shelter"], "name": "Zespół Schron B"}),
                "medical": db.insert(conn, "teams", {"cluster_id": clusters["health"], "name": "Zespół medyczny"}),
                "transport": db.insert(conn, "teams", {"cluster_id": clusters["logistics"], "name": "Zespół transportu"}),
                "logistics": db.insert(conn, "teams", {"cluster_id": clusters["logistics"], "name": "Zespół magazynu i energii"}),
            }
            skill_ids = {code: db.insert(conn, "skills", {"code": code, "name": name, "category": cat})
                         for code, name, cat in SKILLS}
            pin = db.hash_pin(DEMO_PIN)
            for i, (name, role, team, langs, drv, blood, allerg, _skills) in enumerate(PEOPLE):
                first = name.split()[0].lower().translate(str.maketrans("ąćęłńóśźż", "acelnoszz"))
                ids[name] = db.insert(conn, "people", {
                    "org_id": org, "team_id": teams[team] if team else None, "role": role, "full_name": name,
                    "phone": _phone(i), "email": f"{first}.{i}@example.org", "address": f"ul. Przykładowa {i + 3}, Warszawa (demo)",
                    "emergency_name": "Kontakt alarmowy (demo)", "emergency_phone": _phone(i + 50),
                    "driving_license": drv or None, "blood_type": blood, "allergies": allerg or None,
                    "languages": langs, "ui_lang": "uk" if langs.startswith("uk") else "pl", "pin_hash": pin,
                })
            conn.execute("UPDATE people SET status = 'unavailable' WHERE id = ?", (ids["Bartosz Nowicki"],))
            for key, leader in (("shelter_a", "Tomasz Wójcik"), ("shelter_b", "Agnieszka Lewandowska"),
                                ("medical", "Maria Dąbrowska"), ("logistics", "Piotr Kamiński"),
                                ("transport", "Piotr Kamiński")):
                conn.execute("UPDATE teams SET leader_id = ? WHERE id = ?", (ids[leader], teams[key]))
            conn.execute("UPDATE clusters SET lead_id = ? WHERE id = ?", (ids["Agnieszka Lewandowska"], clusters["shelter"]))
            conn.execute("UPDATE clusters SET lead_id = ? WHERE id = ?", (ids["Maria Dąbrowska"], clusters["health"]))
            conn.execute("UPDATE clusters SET lead_id = ? WHERE id = ?", (ids["Piotr Kamiński"], clusters["logistics"]))
            item_ids = {}
            for name, cat, unit, prio, ppd, vul in ITEMS:
                item_ids[cat if cat not in item_ids else name] = db.insert(conn, "items", {
                    "name": name, "category": cat, "unit": unit, "priority_class": prio, "per_person_day": ppd,
                    "vulnerable_only": vul})
            wh_main = db.insert(conn, "warehouses", {"org_id": org, "name": "Magazyn Główny (demo)",
                                                     "address": "ul. Magazynowa 1, Warszawa (demo)",
                                                     "lat": 52.1838, "lon": 21.0205})
            wh_osp = db.insert(conn, "warehouses", {"org_id": org, "name": "Magazyn OSP Sadyba (demo)",
                                                    "address": "Warszawa-Sadyba (demo)", "lat": 52.1912, "lon": 21.0610})
    admin = {**ppl.get_person(conn, ids["Ewa Zielińska"]), "is_ai": False}
    staff_log = {**ppl.get_person(conn, ids["Piotr Kamiński"]), "is_ai": False}
    manager_a = {**ppl.get_person(conn, ids["Tomasz Wójcik"]), "is_ai": False}
    manager_b = {**ppl.get_person(conn, ids["Agnieszka Lewandowska"]), "is_ai": False}
    medic = {**ppl.get_person(conn, ids["Maria Dąbrowska"]), "is_ai": False}
    W = item_ids  # short alias: water, food, fuel, ... and names for duplicates
    formula, kits, wool, diapers, batteries = (W["Mleko modyfikowane"], W["medical"], W["Koce wełniane"],
                                               W["Pieluchy"], W["equipment"])

    # skills held before the crisis
    with db.frozen_time(at(-24 * 20)):
        for name, *_rest, sk in PEOPLE:
            for code, lvl in sk.items():
                ppl.grant_skill(conn, ids[name], skill_ids[code], admin, level=lvl)
        # a past exercise (closed project) for history
        ex = prj.create_project(conn, {"name": "Ćwiczenie ewakuacji szkoły — listopad 2026 (demo)", "kind": "exercise",
                                       "area": "Warszawa-Mokotów", "lead_id": ids["Ewa Zielińska"]}, admin)
        prj.add_status_update(conn, ex, "Ćwiczenie zakończone, ewakuowano 312 osób w 11 minut (dane ćwiczeniowe).",
                              admin)
        prj.set_project_status(conn, ex, "closed", admin)
    with db.frozen_time(at(-24 * 2)):
        gen_training = ppl.create_training(conn, {"title": "Obsługa agregatu prądotwórczego (1 h)",
                                                  "skill_id": skill_ids["generator"], "skill_level": 1,
                                                  "instructor_id": ids["Piotr Kamiński"],
                                                  "starts_at": db.ts(at(-24 * 2)), "duration_h": 1,
                                                  "location": "Magazyn Główny"}, staff_log)
        for n in ("Wiktor Michalski", "Michał Piotrowski"):
            ppl.mark_result(conn, gen_training, ids[n], "passed", staff_log)
        ppl.close_training(conn, gen_training, staff_log)
        cert = ppl.add_certificate(conn, ids["Ołeh Kowalenko"], {
            "name": "Kurs pierwszej pomocy", "issuer": "Szkoła ratownictwa (demo)", "number": "PP/2026/0412",
            "issued_on": (H - timedelta(days=200)).date().isoformat(),
            "expires_on": (H + timedelta(days=530)).date().isoformat(), "skill_id": skill_ids["first_aid"]},
            {**ppl.get_person(conn, ids["Ołeh Kowalenko"])})
        ppl.verify_certificate(conn, cert, True, medic)
        cert_n = ppl.add_certificate(conn, ids["Natalia Grabowska"], {
            "name": "Kurs pierwszej pomocy", "issuer": "Szkoła ratownictwa (demo)", "number": "PP/2024/0077",
            "issued_on": (H - timedelta(days=720)).date().isoformat(),
            "expires_on": (H + timedelta(days=10)).date().isoformat(), "skill_id": skill_ids["first_aid"]},
            {**ppl.get_person(conn, ids["Natalia Grabowska"])})
        ppl.verify_certificate(conn, cert_n, True, medic)
        # worked yesterday (rested now): Ołeh, Wiktor
    with db.frozen_time(at(-30)):
        with db.tx(conn):
            for n, a, b in (("Ołeh Kowalenko", -34, -28), ("Wiktor Michalski", -33, -27), ("Kacper Mazur", -30, -24),
                            ("Dmytro Shevchenko", -31, -25)):
                db.insert(conn, "work_sessions", {"person_id": ids[n], "starts_at": db.ts(at(a)), "ends_at": db.ts(at(b))})
            for lot in [(W["water"], 1200, 200), (W["water"], 1200, 400), (W["food"], 700, 300), (formula, 40, 4),
                        (formula, 60, 180), (W["shelter"], 400, None), (wool, 250, None), (W["fuel"], 600, 365),
                        (W["hygiene"], 300, None), (kits, 25, 700), (batteries, 500, 1500), (diapers, 800, None)]:
                item_id, qty, days = lot
                db.insert(conn, "stock_lots", {"item_id": item_id, "location_kind": "warehouse", "location_id": wh_main,
                                               "qty": qty, "lot_code": f"L{item_id:02d}-{qty}",
                                               "expires_on": (H + timedelta(days=days)).date().isoformat() if days else None})
            for item_id, qty, days in [(W["water"], 300, 250), (W["food"], 100, 280), (W["fuel"], 120, 365)]:
                db.insert(conn, "stock_lots", {"item_id": item_id, "location_kind": "warehouse", "location_id": wh_osp,
                                               "qty": qty, "expires_on": (H + timedelta(days=days)).date().isoformat()})

    # ------------------------------------------------------------ the crisis, hour by hour
    project: dict[str, int] = {}
    sites: dict[str, int] = {}

    def ev(hours: float, fn: Callable[[], None]) -> None:
        events.append((at(hours), fn))

    def start_project() -> None:
        project["id"] = prj.create_project(conn, {
            "name": "Blackout Mokotów — grudzień 2026 (scenariusz demo)", "kind": "operation",
            "area": "Warszawa-Mokotów",
            "description": "Zimowy blackout po incydencie w sieci energetycznej (scenariusz fikcyjny). Temperatura −9°C. "
                           "Cel: ciepłe i bezpieczne miejsca schronienia, woda, opieka nad osobami wrażliwymi.",
            "lead_id": ids["Ewa Zielińska"]}, admin)
        prj.add_status_update(conn, project["id"], "Brak zasilania w dzielnicy po incydencie w sieci (scenariusz). "
                                                   "Uruchomiono sztab kryzysowy.", admin, level="critical")
    ev(-14, start_project)

    def open_sites() -> None:
        # prefer 24 h points; in Warsaw they are rare (about 1.4 % of points), then "set hours", then any
        chosen: list[dict] = []
        for availability in ("Całodobowa", "Określone godziny", None):
            for p in shl.search(conn, near_lat=CENTER[0], near_lon=CENTER[1], radius_km=3.0,
                                availability=availability, limit=60):
                if len(chosen) < 2 and all(shl.km(p["lat"], p["lon"], c["lat"], c["lon"]) > 0.6 for c in chosen):
                    chosen.append(p)
        for key, label, cap, team, mgr, power in (("A", "Schronienie A", 150, teams["shelter_a"], ids["Tomasz Wójcik"],
                                                    "generator"),
                                                   ("B", "Schronienie B", 80, teams["shelter_b"],
                                                    ids["Agnieszka Lewandowska"], "grid")):
            psp = chosen.pop(0) if chosen else None
            sites[key] = prj.activate_shelter(
                conn, project["id"], psp["id"] if psp else None, admin, capacity=cap, team_id=team, manager_id=mgr,
                name=f"{label} — {psp['address']}" if psp else f"{label} (miejsce doraźne, demo)",
                lat=None if psp else CENTER[0] + (0.004 if key == "A" else -0.006),
                lon=None if psp else CENTER[1] + (0.002 if key == "A" else -0.008), power=power)
    ev(-13.8, open_sites)
    ev(-13.5, lambda: prj.add_note(conn, project["id"], "Radio, kanał 3: przed Schronieniem A kolejka ok. 40 osób, "
                                                        "w tym seniorzy z pobliskiego domu opieki.", manager_a, "radio"))

    def stock_sites() -> None:
        inv.transfer(conn, W["water"], 310, "warehouse", wh_main, "site", sites["A"], staff_log, project_id=project["id"])
        inv.transfer(conn, W["food"], 100, "warehouse", wh_main, "site", sites["A"], staff_log, project_id=project["id"])
        inv.transfer(conn, W["shelter"], 120, "warehouse", wh_main, "site", sites["A"], staff_log, project_id=project["id"])
        inv.transfer(conn, W["water"], 300, "warehouse", wh_main, "site", sites["B"], staff_log, project_id=project["id"])
        inv.transfer(conn, W["food"], 80, "warehouse", wh_main, "site", sites["B"], staff_log, project_id=project["id"])
        inv.transfer(conn, wool, 60, "warehouse", wh_main, "site", sites["B"], staff_log, project_id=project["id"])
        with db.tx(conn):  # a small ration lot that is already past its date (found in the shelter's own store)
            db.insert(conn, "stock_lots", {"item_id": W["food"], "location_kind": "site", "location_id": sites["A"],
                                           "qty": 10, "lot_code": "SKLEPIK-01",
                                           # 2 days back: already expired when the seed's earlier events run
                                           # (1 day back was still valid before 13:00 UTC and got used up)
                                           "expires_on": (H - timedelta(days=2)).date().isoformat()})
    ev(-13, stock_sites)

    def assets() -> None:
        with db.tx(conn):
            for vals in (
                {"name": "Agregat 5 kVA #1", "kind": "generator", "serial": "GEN-5K-001", "status": "in_use",
                 "location_kind": "site", "location_id": sites["A"], "project_id": project["id"],
                 "team_id": teams["logistics"], "fuel_capacity_l": 25, "fuel_level_l": 25, "fuel_at": db.ts(),
                 "fuel_rate_lph": 1.8},
                {"name": "Agregat 10 kVA #2", "kind": "generator", "serial": "GEN-10K-002", "status": "available",
                 "location_kind": "warehouse", "location_id": wh_main, "fuel_capacity_l": 40, "fuel_level_l": 40,
                 "fuel_at": db.ts(), "fuel_rate_lph": 3.2},
                {"name": "Bus 9-osobowy (demo)", "kind": "vehicle", "serial": "VAN-01", "status": "in_use",
                 "location_kind": "warehouse", "location_id": wh_main, "project_id": project["id"],
                 "team_id": teams["transport"]},
                {"name": "Radiotelefony PMR ×6", "kind": "radio", "serial": "PMR-SET-1", "status": "in_use",
                 "location_kind": "site", "location_id": sites["A"], "project_id": project["id"]},
                {"name": "Nagrzewnica olejowa", "kind": "heater", "serial": "HEAT-07", "status": "in_use",
                 "location_kind": "site", "location_id": sites["B"], "project_id": project["id"]},
            ):
                db.insert(conn, "assets", vals)
    ev(-12.9, assets)
    ev(-12, lambda: prj.add_status_update(conn, project["id"], "Temperatura −9°C. Priorytet: ogrzewanie i woda pitna "
                                                               "dla osób starszych i dzieci.", admin, level="warning"))
    ev(-11, lambda: prj.record_occupancy(conn, sites["A"], 64, manager_a, vulnerable=18))
    ev(-10, lambda: prj.add_note(conn, project["id"], "Telefon od administratora bloku przy ul. Puławskiej: trzy osoby "
                                                      "leżące bez ogrzewania, proszą o wizytę.", manager_a, "phone"))

    def refill_generator() -> None:
        with db.tx(conn):  # tank checked and topped up to a known level
            conn.execute("UPDATE assets SET fuel_level_l = 18, fuel_at = ? WHERE serial = 'GEN-5K-001'", (db.ts(),))
    ev(-8.6, refill_generator)

    def morning_tasks() -> None:
        prj.create_task(conn, {"project_id": project["id"], "title": "Odwiedzić samotne osoby starsze — ul. Puławska 100–140",
                               "description": "Trzy osoby leżące, brak ogrzewania (zgłoszenie telefoniczne).",
                               "severity": 4, "people_affected": 3, "vulnerable": 1,
                               "required_skill_id": skill_ids["first_aid"]}, manager_a)
        t2 = prj.create_task(conn, {"project_id": project["id"], "site_id": sites["A"],
                                    "title": "Rozładunek koców termicznych", "severity": 2}, staff_log)
        prj.assign_task(conn, t2, ids["Kacper Mazur"], staff_log)
        prj.set_task_status(conn, t2, "done", staff_log)
    ev(-8, morning_tasks)
    ev(-6, lambda: prj.record_occupancy(conn, sites["A"], 97, manager_a, vulnerable=25))
    ev(-5, lambda: prj.add_note(conn, project["id"], "Do Schronienia B dotarła rodzina z Ukrainy (5 osób, w tym niemowlę). "
                                                     "Potrzebny tłumacz i mleko modyfikowane.", manager_b, "in_person"))

    def ua_family() -> None:
        tid = prj.create_task(conn, {"project_id": project["id"], "site_id": sites["B"],
                                     "title": "Rodzina z Ukrainy (5 os.) — rejestracja i tłumaczenie",
                                     "severity": 3, "people_affected": 5, "vulnerable": 1, "language": "uk",
                                     "required_skill_id": skill_ids["interpreter_uk"]}, manager_b)
        prj.assign_task(conn, tid, ids["Iryna Bondarenko"], manager_b)
        prj.set_task_status(conn, tid, "in_progress", manager_b)
    ev(-4.8, ua_family)
    ev(-4, lambda: prj.record_occupancy(conn, sites["B"], 46, manager_b, vulnerable=9))
    ev(-3, lambda: prj.add_status_update(conn, project["id"], "Operator sieci szacuje przywrócenie zasilania za co najmniej "
                                                              "24 h (scenariusz).", admin, level="warning"))
    ev(-2.5, lambda: prj.record_occupancy(conn, sites["A"], 118, manager_a, vulnerable=31,
                                          note="w tym 6 dzieci poniżej 3 lat"))
    ev(-2, lambda: prj.add_note(conn, project["id"], "Radio, kanał 3: agregat w Schronieniu A — zostało około połowy "
                                                     "zbiornika.", manager_a, "radio"))

    def kitchen_task() -> None:
        tid = prj.create_task(conn, {"project_id": project["id"], "site_id": sites["B"],
                                     "title": "Przygotować gorący posiłek na wieczór", "severity": 3, "people_affected": 46,
                                     "required_skill_id": skill_ids["cooking"]}, manager_b)
        prj.assign_task(conn, tid, ids["Karolina Wieczorek"], manager_b)
    ev(-1.8, kitchen_task)

    # water handed out in three batches (gives a measured burn rate next to the modelled one)
    ev(-9, lambda: inv.consume(conn, W["water"], sites["A"], 45, manager_a, note="wydawanie wody"))
    ev(-5, lambda: inv.consume(conn, W["water"], sites["A"], 50, manager_a, note="wydawanie wody"))
    ev(-1.2, lambda: inv.consume(conn, W["water"], sites["A"], 55, manager_a, note="wydawanie wody"))
    ev(-1.1, lambda: inv.consume(conn, W["food"], sites["A"], 10, manager_a, note="obiad, część racji"))
    ev(-1, lambda: ppl.set_self_fatigue(conn, ids["Anna Kowalska"], 4, {**ppl.get_person(conn, ids["Anna Kowalska"])}))

    def urgent_tasks() -> None:
        prj.create_task(conn, {"project_id": project["id"], "site_id": sites["A"],
                               "title": "Dowieźć wodę pitną do Schronienia A", "severity": 5, "people_affected": 118,
                               "vulnerable": 1, "required_skill_id": skill_ids["driving_b"],
                               "description": "Zapas wody na mniej niż 12 h przy obecnym obłożeniu."}, manager_a)
    ev(-0.9, urgent_tasks)

    def generator_check() -> None:
        with db.tx(conn):
            conn.execute("UPDATE assets SET fuel_level_l = 10.5, fuel_at = ? WHERE serial = 'GEN-5K-001'", (db.ts(),))
        prj.create_task(conn, {"project_id": project["id"], "site_id": sites["A"],
                               "title": "Uzupełnić paliwo w agregacie (Schronienie A)", "severity": 4,
                               "people_affected": 118, "vulnerable": 1, "required_skill_id": skill_ids["generator"]},
                        manager_a)
    ev(-0.5, generator_check)

    # run the history in time order
    for when, fn in sorted(events, key=lambda e: e[0]):
        with db.frozen_time(when):
            fn()

    # ------------------------------------------------------------ work sessions and shifts (current state)
    P = project["id"]
    with db.tx(conn):
        def shift(title: str, site: str | None, skill: str | None, a: float, b: float, n: int = 1,
                  lang: str | None = None) -> int:
            return db.insert(conn, "shifts", {"project_id": P, "site_id": sites[site] if site else None, "title": title,
                                              "required_skill_id": skill_ids[skill] if skill else None,
                                              "starts_at": db.ts(at(a)), "ends_at": db.ts(at(b)), "headcount": n,
                                              "language": lang})
        s_med_day = shift("Punkt medyczny — popołudnie", "A", "first_aid", -2, 4, 2)
        s_med_night = shift("Punkt medyczny — noc", "A", "first_aid", 4, 10, 2)
        s_reg_night = shift("Rejestracja — noc", "A", "registration", 4, 10, 1)
        s_gen_day = shift("Agregat — dyżur techniczny (dzień)", "A", "generator", -6, 0)
        s_gen_eve = shift("Agregat — dyżur techniczny (wieczór)", "A", "generator", 0, 8)
        s_kitchen = shift("Kuchnia — wieczór", "B", "cooking", 1, 6, 2)
        shift("Transport wody", None, "driving_b", 1, 3, 1)
        shift("Tłumacz — dyżur nocny", "B", "interpreter_uk", 6, 12, 1, "uk")
        shift("Punkt medyczny — rano", "A", "first_aid", 10, 16, 2)

        def assign_raw(shift_id: int, name: str) -> None:
            with db.frozen_time(at(-3)):
                db.insert(conn, "shift_assignments", {"shift_id": shift_id, "person_id": ids[name],
                                                      "assigned_by": str(ids["Tomasz Wójcik"])})
        for sid, n in ((s_med_day, "Paweł Zając"), (s_med_day, "Natalia Grabowska"), (s_med_night, "Anna Kowalska"),
                       (s_med_night, "Maria Dąbrowska"), (s_reg_night, "Zofia Krawczyk"), (s_gen_day, "Michał Piotrowski"),
                       (s_gen_eve, "Michał Piotrowski"), (s_kitchen, "Karolina Wieczorek"),
                       (s_kitchen, "Magdalena Król")):
            assign_raw(sid, n)

        def session(name: str, a: float, b: float | None, shift_id: int | None = None) -> None:
            db.insert(conn, "work_sessions", {"person_id": ids[name], "project_id": P, "shift_id": shift_id,
                                              "starts_at": db.ts(at(a)), "ends_at": db.ts(at(b)) if b is not None else None})
        session("Anna Kowalska", -16, -8)
        session("Anna Kowalska", -7, -1)
        session("Paweł Zając", -2, None, s_med_day)
        session("Natalia Grabowska", -2, None, s_med_day)
        session("Michał Piotrowski", -6, None, s_gen_day)
        session("Tomasz Wójcik", -5, None)
        session("Oksana Melnyk", -3, None)
        session("Iryna Bondarenko", -4, None)
        session("Piotr Kamiński", -6, None)
        session("Jan Pawlak", -5, None)
        session("Zofia Krawczyk", -16, -12)
        session("Karolina Wieczorek", -12, -8)
        for n in ("Paweł Zając", "Natalia Grabowska", "Michał Piotrowski", "Tomasz Wójcik", "Oksana Melnyk",
                  "Iryna Bondarenko", "Piotr Kamiński", "Jan Pawlak"):
            conn.execute("UPDATE people SET status = 'on_shift' WHERE id = ?", (ids[n],))
        # reservation already in place for shelter B
    inv.create_reservation(conn, W["food"], 40, wh_main, staff_log, site_id=sites["B"], project_id=P, priority=3,
                           needed_by=db.ts(at(12)))
    ppl.add_certificate(conn, ids["Julia Adamczyk"], {
        "name": "Kurs pierwszej pomocy", "issuer": "Szkoła ratownictwa (demo)", "number": "PP/2026/1180",
        "issued_on": (H - timedelta(days=40)).date().isoformat(),
        "expires_on": (H + timedelta(days=325)).date().isoformat(), "skill_id": skill_ids["first_aid"]},
        {**ppl.get_person(conn, ids["Julia Adamczyk"])})
    tomorrow_10 = (H + timedelta(days=1)).astimezone(__import__("zoneinfo").ZoneInfo(config.TIMEZONE)).replace(
        hour=10, minute=0)
    fa = ppl.create_training(conn, {"title": "Pierwsza pomoc — kurs podstawowy (4 h)", "skill_id": skill_ids["first_aid"],
                                    "skill_level": 1, "validity_days": 365, "instructor_id": ids["Maria Dąbrowska"],
                                    "starts_at": db.ts(tomorrow_10), "duration_h": 4, "capacity": 12,
                                    "location": "Schronienie B, sala na parterze"}, medic)
    for n in ("Helena Majewska", "Kacper Mazur", "Karolina Wieczorek"):
        ppl.enroll(conn, fa, ids[n], medic)
    ppl.create_training(conn, {"title": "Umacnianie wałów — worki z piaskiem (1 h)", "skill_id": skill_ids["sandbags"],
                               "skill_level": 1, "instructor_id": ids["Piotr Kamiński"],
                               "starts_at": db.ts(tomorrow_10 + timedelta(days=1)), "duration_h": 1,
                               "location": "Magazyn Główny"}, staff_log)
    with db.tx(conn):
        conn.execute("DELETE FROM notifications")  # start the demo with a clean bell
    return {"project_id": P, "sites": sites, "people": len(PEOPLE), "chain": logbook.verify_chain(conn)}
