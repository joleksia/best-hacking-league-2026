"""Demo scenario for v2: one flood incident, 15 people, 2 warehouses, a shelter, tasks with and without estimates.
`make reset` adds the showcase layer: two more active incidents nearby (a hall fire in Kędzierzyn-Koźle and a train
derailment near Brzeg) with 6 more volunteers, so the demo shows several projects at once. The tests use the base
scenario only (one active project), because code picks the project by itself when only one is active.

Times are relative to now, so the demo always looks live. Chosen so every branch of the tree has something to do:
- Marta has worked 10 h straight (over 100 %), Piotr 5 h (about 63 %), the rest are fresh or off duty;
- one job is past its expected end (check card), one ongoing task has no estimate, one taper task;
- water at the shelter is below its minimum (stock alert); one victim is missing (alert).
Showcase layer: Łukasz is at about 88 % on the evacuation (fatigue warning), blankets at the sports hall and first-aid
kits at the station are below their minimum, the passenger transport is past its expected end (check card), and two
tasks wait for people (the assistant or the autopilot can staff them).

Run: make reset  (= python -m v2 seed, from the repo root; writes v2/data/lacznik.db, replacing it)
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
from datetime import datetime, timedelta

from . import clock, db

PEOPLE = [
    # name, phone, role, languages, skills {skill: level}
    ("Ewa Zielińska", "+48 600 100 001", "supervisor", "pl,en", {}),
    ("Tomasz Wójcik", "+48 600 100 002", "supervisor", "pl", {"driver": 2}),
    ("Marta Nowak", "+48 600 100 003", "volunteer", "pl", {"first aid": 3}),
    ("Piotr Kamiński", "+48 600 100 004", "volunteer", "pl,en", {"driver": 3}),
    ("Anna Lewandowska", "+48 600 100 005", "volunteer", "pl", {"first aid": 2}),
    ("Ołeh Kowalenko", "+48 600 100 006", "volunteer", "uk,pl,ru", {"logistics": 2}),
    ("Katarzyna Wiśniewska", "+48 600 100 007", "volunteer", "pl,en", {"first aid": 1, "cooking": 2}),
    ("Michał Dąbrowski", "+48 600 100 008", "volunteer", "pl", {"logistics": 3, "driver": 1}),
    ("Zofia Mazur", "+48 600 100 009", "volunteer", "pl", {"cooking": 3}),
    ("Jan Krawczyk", "+48 600 100 010", "volunteer", "pl", {"driver": 2}),
    ("Iryna Bondarenko", "+48 600 100 011", "volunteer", "uk,ru", {"first aid": 2}),
    ("Paweł Zając", "+48 600 100 012", "volunteer", "pl,en", {"logistics": 1}),
    ("Agnieszka Król", "+48 600 100 013", "volunteer", "pl", {}),
    ("Krzysztof Wieczorek", "+48 600 100 014", "volunteer", "pl", {"driver": 1}),
    ("Natalia Jabłońska", "+48 600 100 015", "volunteer", "pl,en", {"first aid": 1}),
]

DEMO_PIN = "1234"


def iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S")


def pin_hash(pin: str, person_id: int) -> str:
    # demo only; the auth step replaces this with a salted KDF
    return hashlib.sha256(f"{person_id}:{pin}".encode()).hexdigest()


def seed(conn: sqlite3.Connection, now: datetime | None = None, showcase: bool = False) -> dict[str, int]:
    """Fill an empty database. Returns a few ids the tests use. showcase=True adds the two extra incidents."""
    now = now or clock.now()
    ids: dict[str, int] = {}
    with db.tx(conn):
        for name, phone, role, langs, skills in PEOPLE:
            pid = conn.execute("INSERT INTO people(name, phone, role, languages) VALUES (?, ?, ?, ?)",
                               (name, phone, role, langs)).lastrowid
            conn.execute("UPDATE people SET pin_hash = ? WHERE id = ?", (pin_hash(DEMO_PIN, pid), pid))
            for skill, level in skills.items():
                conn.execute("INSERT INTO person_skills VALUES (?, ?, ?)", (pid, skill, level))
            ids[name.split()[0].lower()] = pid

        inc = conn.execute("INSERT INTO incidents(name, type, location, lat, lon, started_at) VALUES "
                           "('Powódź Nysa', 'flood', 'Nysa, opolskie', 50.4747, 17.3344, ?)",
                           (iso(now - timedelta(hours=14)),)).lastrowid
        ids["incident"] = inc
        conn.execute("INSERT INTO incidents(name, type, location, lat, lon, status, started_at, closed_at) VALUES "
                     "('Pożar Opole (ćwiczenia)', 'fire', 'Opole', 50.6751, 17.9213, 'closed', ?, ?)",
                     (iso(now - timedelta(days=3)), iso(now - timedelta(days=2))))
        conn.execute("INSERT INTO incident_members VALUES (?, ?, 'lead')", (inc, ids["ewa"]))
        conn.execute("INSERT INTO incident_members VALUES (?, ?, 'supervisor')", (inc, ids["tomasz"]))
        for key in ("marta", "piotr", "anna", "ołeh", "katarzyna", "michał", "zofia", "jan", "iryna", "paweł"):
            conn.execute("INSERT INTO incident_members VALUES (?, ?, 'member')", (inc, ids[key]))

        # places, items, stock
        wh_a = conn.execute("INSERT INTO places(name, kind, lat, lon) VALUES ('Magazyn A Opole', 'warehouse', "
                            "50.6683, 17.9231)").lastrowid
        wh_b = conn.execute("INSERT INTO places(name, kind, lat, lon) VALUES ('Magazyn B Nysa', 'warehouse', "
                            "50.4790, 17.3290)").lastrowid
        shelter = conn.execute("INSERT INTO places(name, kind, incident_id, lat, lon) VALUES "
                               "('Szkoła Podstawowa nr 2 Nysa', 'shelter', ?, 50.4720, 17.3380)",
                               (inc,)).lastrowid
        ids.update(warehouse_a=wh_a, warehouse_b=wh_b, shelter=shelter)
        items = {"woda 1.5 l": ("bottles", 200), "koc": ("pcs", 50), "racja żywnościowa": ("pcs", 150),
                 "apteczka": ("pcs", 5)}
        item_ids = {}
        for name, (unit, minimum) in items.items():
            item_ids[name] = conn.execute("INSERT INTO items(name, unit, min_level) VALUES (?, ?, ?)",
                                          (name, unit, minimum)).lastrowid
        stock = [("woda 1.5 l", wh_a, 2400), ("woda 1.5 l", wh_b, 600), ("woda 1.5 l", shelter, 120),
                 ("koc", wh_a, 300), ("koc", shelter, 80), ("racja żywnościowa", wh_b, 900),
                 ("racja żywnościowa", shelter, 160), ("apteczka", wh_a, 40), ("apteczka", shelter, 6)]
        for item, place, qty in stock:
            conn.execute("INSERT INTO stock VALUES (?, ?, ?)", (item_ids[item], place, qty))
        ids["water"] = item_ids["woda 1.5 l"]

        conn.executemany("INSERT INTO assets(name, kind, place_id, status, note) VALUES (?, ?, ?, ?, ?)", [
            ("Agregat 5 kW #1", "generator", shelter, "in use", "fuel 40%"),
            ("Bus Ford Transit", "vehicle", wh_b, "ok", None),
            ("Pompa szlamowa", "pump", wh_a, "broken", "waiting for parts"),
        ])

        # tasks: (key, title, type, skill, headcount, place, started h ago, estimate h)
        tasks = [
            ("medical", "Punkt medyczny w szkole", "ongoing", "first aid", 2, "Szkoła Podstawowa nr 2 Nysa", 10, None),
            ("transport", "Transport wody z Magazynu B", "job", "driver", 1, "Magazyn B Nysa", 5, 4),
            ("kitchen", "Kuchnia polowa", "ongoing", "cooking", 1, "Szkoła Podstawowa nr 2 Nysa", 2, 6),
            ("sorting", "Sortowanie darów", "taper", "logistics", 2, "Magazyn B Nysa", 1, 3),
        ]
        for key, title, ttype, skill, head, place, ago, est in tasks:
            start = now - timedelta(hours=ago)
            end = iso(start + timedelta(hours=est)) if est else None
            ids[f"task_{key}"] = conn.execute(
                "INSERT INTO tasks(incident_id, title, type, skill, headcount, place, started_at, estimate_h, "
                "expected_end) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (inc, title, ttype, skill, head, place, iso(start), est, end)).lastrowid

        # who is on duty since when, on which task
        on_duty = [("marta", "task_medical", 10, True), ("anna", "task_medical", 3, False),
                   ("piotr", "task_transport", 5, True), ("zofia", "task_kitchen", 2, True),
                   ("michał", "task_sorting", 1, True)]
        for person, task, ago, lead in on_duty:
            start = iso(now - timedelta(hours=ago))
            conn.execute("UPDATE people SET duty = 'on' WHERE id = ?", (ids[person],))
            conn.execute("INSERT INTO duty_log(person_id, started) VALUES (?, ?)", (ids[person], start))
            conn.execute("INSERT INTO assignments(task_id, person_id, is_lead, assigned_at) VALUES (?, ?, ?, ?)",
                         (ids[task], ids[person], int(lead), start))
        conn.execute("UPDATE tasks SET status = 'staffed' WHERE id IN (?, ?, ?)",
                     (ids["task_medical"], ids["task_transport"], ids["task_kitchen"]))

        # Katarzyna finished a 7 h block 2 h ago and is resting; Jan worked yesterday
        conn.execute("INSERT INTO duty_log(person_id, started, ended) VALUES (?, ?, ?)",
                     (ids["katarzyna"], iso(now - timedelta(hours=9)), iso(now - timedelta(hours=2))))
        conn.execute("UPDATE people SET duty = 'resting', resting_until = ? WHERE id = ?",
                     (iso(now + timedelta(hours=6)), ids["katarzyna"]))
        conn.execute("INSERT INTO duty_log(person_id, started, ended) VALUES (?, ?, ?)",
                     (ids["jan"], iso(now - timedelta(hours=30)), iso(now - timedelta(hours=24))))

        conn.executemany("INSERT INTO victims(incident_id, name, status, place_id, note) VALUES (?, ?, ?, ?, ?)", [
            (inc, None, "injured", shelter, "light injuries, treated at the medical point"),
            (inc, "Bartosz Pawlak", "missing", None, "last seen ul. Mostowa"),
            (inc, "Irena Szymańska", "hospitalized", None, "Szpital Nysa"),
        ])
        # onboarded with minimum data: details wait for the grouped completion task
        conn.executemany("INSERT INTO missing_info(incident_id, subject, field) VALUES (?, ?, ?)", [
            (inc, f"person:{ids['agnieszka']}", "skills"), (inc, f"person:{ids['agnieszka']}", "emergency contact"),
            (inc, f"person:{ids['natalia']}", "blood type"),
        ])

    from .tools.base import log
    with db.tx(conn):
        log(conn, None, "seed", "Demo scenario loaded", incident_id=inc)
    if showcase:
        seed_showcase(conn, now, ids)
    return ids


SHOWCASE_PEOPLE = [
    # name, phone, languages, skills
    ("Łukasz Grabowski", "+48 600 100 016", "pl", {"driver": 2}),
    ("Marek Lis", "+48 600 100 017", "pl", {"driver": 1}),
    ("Ewelina Kaczmarek", "+48 600 100 018", "pl,en", {"logistics": 2}),
    ("Olena Szewczenko", "+48 600 100 019", "uk,pl,ru", {"first aid": 2}),
    ("Joanna Wróbel", "+48 600 100 020", "pl,en", {"first aid": 1}),
    ("Damian Sikora", "+48 600 100 021", "pl", {"driver": 2, "logistics": 1}),
]


def _incident(conn, now, ids, key, name, itype, location, lat, lon, started_h, lead, members, place, items, tasks,
              on_duty, victims, note):
    """One showcase incident: members, an incident place with stock, tasks, who is on duty, victims, a field note."""
    iid = conn.execute("INSERT INTO incidents(name, type, location, lat, lon, started_at) VALUES (?, ?, ?, ?, ?, ?)",
                       (name, itype, location, lat, lon, iso(now - timedelta(hours=started_h)))).lastrowid
    ids[f"incident_{key}"] = iid
    conn.execute("INSERT INTO incident_members VALUES (?, ?, 'lead')", (iid, ids[lead]))
    for m in members:
        conn.execute("INSERT INTO incident_members VALUES (?, ?, 'member')", (iid, ids[m]))
    pname, plat, plon = place
    pid = conn.execute("INSERT INTO places(name, kind, incident_id, lat, lon) VALUES (?, 'shelter', ?, ?, ?)",
                       (pname, iid, plat, plon)).lastrowid
    ids[f"place_{key}"] = pid
    for item, qty in items:
        item_id = conn.execute("SELECT id FROM items WHERE name = ?", (item,)).fetchone()[0]
        conn.execute("INSERT INTO stock VALUES (?, ?, ?)", (item_id, pid, qty))
    for tkey, title, ttype, skill, lang, head, ago, est in tasks:
        start = now - timedelta(hours=ago)
        ids[f"task_{tkey}"] = conn.execute(
            "INSERT INTO tasks(incident_id, title, type, skill, language, headcount, place, started_at, estimate_h, "
            "expected_end) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (iid, title, ttype, skill, lang, head, pname, iso(start), est,
             iso(start + timedelta(hours=est)) if est else None)).lastrowid
    staffed = set()
    for person, task, ago, lead_flag in on_duty:
        start = iso(now - timedelta(hours=ago))
        conn.execute("UPDATE people SET duty = 'on' WHERE id = ?", (ids[person],))
        conn.execute("INSERT INTO duty_log(person_id, started) VALUES (?, ?)", (ids[person], start))
        conn.execute("INSERT INTO assignments(task_id, person_id, is_lead, assigned_at) VALUES (?, ?, ?, ?)",
                     (ids[task], ids[person], int(lead_flag), start))
        staffed.add(task)
    for task in staffed:
        need = conn.execute("SELECT headcount FROM tasks WHERE id = ?", (ids[task],)).fetchone()[0]
        have = conn.execute("SELECT COUNT(*) FROM assignments WHERE task_id = ? AND ended_at IS NULL",
                            (ids[task],)).fetchone()[0]
        if have >= need:
            conn.execute("UPDATE tasks SET status = 'staffed' WHERE id = ?", (ids[task],))
    conn.executemany("INSERT INTO victims(incident_id, name, status, place_id, note) VALUES (?, ?, ?, ?, ?)",
                     [(iid, vname, status, pid if at_place else None, vnote) for vname, status, at_place, vnote in victims])
    reporter, importance, summary, original = note
    conn.execute("INSERT INTO incident_notes(incident_id, person_id, importance, summary, original, created_at) "
                 "VALUES (?, ?, ?, ?, ?, ?)", (iid, ids[reporter], importance, summary, original,
                                                iso(now - timedelta(minutes=40))))
    return iid


def seed_showcase(conn: sqlite3.Connection, now: datetime, ids: dict[str, int]) -> None:
    """Two more active incidents near Nysa, for the demo: several projects on the map, the dashboard and in chat."""
    from .tools.base import log
    with db.tx(conn):
        for name, phone, langs, skills in SHOWCASE_PEOPLE:
            pid = conn.execute("INSERT INTO people(name, phone, role, languages) VALUES (?, ?, 'volunteer', ?)",
                               (name, phone, langs)).lastrowid
            conn.execute("UPDATE people SET pin_hash = ? WHERE id = ?", (pin_hash(DEMO_PIN, pid), pid))
            for skill, level in skills.items():
                conn.execute("INSERT INTO person_skills VALUES (?, ?, ?)", (pid, skill, level))
            ids[name.split()[0].lower()] = pid

        fire = _incident(
            conn, now, ids, "fire", "Pożar hali magazynowej, Kędzierzyn-Koźle", "fire", "Kędzierzyn-Koźle, opolskie",
            50.3497, 18.2264, 8, "tomasz", ["łukasz", "marek", "ewelina", "krzysztof"],
            ("Hala sportowa MOSiR Kędzierzyn-Koźle", 50.3445, 18.2120),
            [("woda 1.5 l", 300), ("koc", 40), ("racja żywnościowa", 120)],
            [("evacuation", "Ewakuacja mieszkańców ul. Portowej", "job", "driver", None, 2, 1, 3),
             ("water_ff", "Punkt wody dla strażaków", "ongoing", "logistics", None, 1, 3, None),
             ("night", "Punkt noclegowy w hali sportowej", "ongoing", None, None, 2, 0.5, None)],
            [("łukasz", "task_evacuation", 7, True), ("marek", "task_evacuation", 1, False),
             ("ewelina", "task_water_ff", 3, True)],
            [(None, "injured", True, "smoke inhalation, treated on site"), (None, "injured", True, "minor burns"),
             ("Henryk Nowicki", "hospitalized", False, "Szpital Kędzierzyn-Koźle")],
            ("ewelina", "action", "Firefighters at gate 2 ask for 200 more bottles of water.",
             "Strażacy przy bramie nr 2 proszą o kolejne 200 butelek wody."))

        train = _incident(
            conn, now, ids, "train", "Wykolejenie pociągu pod Brzegiem", "derailment", "Brzeg, opolskie",
            50.8607, 17.4669, 5, "ewa", ["olena", "joanna", "damian", "natalia"],
            ("Dworzec PKP Brzeg", 50.8571, 17.4758),
            [("woda 1.5 l", 200), ("koc", 60), ("apteczka", 3)],
            [("passengers", "Punkt pomocy pasażerom na dworcu", "ongoing", "first aid", None, 2, 4, None),
             ("bus", "Transport pasażerów do Wrocławia", "job", "driver", None, 1, 3, 2),
             ("families", "Informacja telefoniczna dla rodzin", "job", None, "uk", 1, 0.5, 4)],
            [("olena", "task_passengers", 4, True), ("joanna", "task_passengers", 4, False),
             ("damian", "task_bus", 3, True)],
            [(None, "injured", True, "bruises, first aid at the station"), (None, "injured", True, "sprained ankle"),
             (None, "injured", True, "cut on the forehead"), ("Wiesław Kubiak", "hospitalized", False, "Szpital Brzeg"),
             ("Alicja Kubiak", "hospitalized", False, "Szpital Brzeg")],
            ("olena", "info", "About 40 passengers are waiting at the station; several are Ukrainian speakers.",
             "На вокзалі чекає близько 40 пасажирів, кілька говорять українською."))

        log(conn, None, "seed", "Showcase incident loaded: hall fire in Kędzierzyn-Koźle", incident_id=fire)
        log(conn, None, "seed", "Showcase incident loaded: train derailment near Brzeg", incident_id=train)


def main() -> None:
    path = db.DATA_DIR / "lacznik.db"
    db.DATA_DIR.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        p = path.with_name(path.name + suffix)
        if p.exists():
            p.unlink()
    conn = db.connect(path)
    showcase = os.environ.get("LACZNIK_V2_SHOWCASE", "1") != "0"
    seed(conn, showcase=showcase)
    people = conn.execute("SELECT COUNT(*) FROM people").fetchone()[0]
    active = [r[0] for r in conn.execute("SELECT name FROM incidents WHERE status = 'active' ORDER BY id")]
    print(f"Seeded {path}: {people} people, {len(active)} active projects ({', '.join(active)}), PIN {DEMO_PIN}")


if __name__ == "__main__":
    from . import config
    config.load_env()
    main()
