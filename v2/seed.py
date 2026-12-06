"""Demo scenario for v2: one flood incident, 15 people, 2 warehouses, a shelter, tasks with and without estimates.

Times are relative to now, so the demo always looks live. Chosen so every branch of the tree has something to do:
- Marta has worked 10 h straight (over 100 %), Piotr 5 h (about 63 %), the rest are fresh or off duty;
- one job is past its expected end (check card), one ongoing task has no estimate, one taper task;
- water at the shelter is below its minimum (stock alert); one victim is missing (alert).

Run: make reset  (= python -m v2 seed, from the repo root; writes v2/data/lacznik.db, replacing it)
"""
from __future__ import annotations

import hashlib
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


def seed(conn: sqlite3.Connection, now: datetime | None = None) -> dict[str, int]:
    """Fill an empty database. Returns a few ids the tests use."""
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
    return ids


def main() -> None:
    path = db.DATA_DIR / "lacznik.db"
    db.DATA_DIR.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        p = path.with_name(path.name + suffix)
        if p.exists():
            p.unlink()
    conn = db.connect(path)
    ids = seed(conn)
    print(f"Seeded {path}: {len(PEOPLE)} people, incident #{ids['incident']}, PIN {DEMO_PIN}")


if __name__ == "__main__":
    from . import config
    config.load_env()
    main()
