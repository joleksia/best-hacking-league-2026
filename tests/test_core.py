"""Core services: log chain, fatigue/shift rules, inventory, trainings, permissions."""
from __future__ import annotations

import pytest

from lacznik import config, db, logbook
from lacznik.services import ServiceError
from lacznik.services import fatigue as fat
from lacznik.services import inventory as inv
from lacznik.services import people as ppl
from lacznik.services import projects as prj
from lacznik.services.people import SYSTEM_ACTOR

from .conftest import pid, shift_id, staff


def test_seed_chain_is_valid_and_tamper_is_detected(conn):
    res = logbook.verify_chain(conn)
    assert res["ok"] and res["checked"] > 50
    victim = db.scalar(conn, "SELECT id FROM log WHERE kind = 'comm' ORDER BY id LIMIT 1")
    conn.execute("UPDATE log SET text = 'zmienione' WHERE id = ?", (victim,))
    bad = logbook.verify_chain(conn)
    assert not bad["ok"] and bad["first_bad_id"] == victim


def test_scenario_produces_the_two_fatigue_swaps(conn):
    issues = {(i["person"], i["kind"]): i for i in fat.watch(conn)}
    anna = issues[("Anna Kowalska", "swap")]
    assert "hours_24h" in anna["violations"]
    assert anna["replacement"]["name"] == "Ołeh Kowalenko"
    michal = issues[("Michał Piotrowski", "swap")]
    assert {"continuous", "hours_24h"} & set(michal["violations"])
    assert michal["replacement"]["name"] == "Wiktor Michalski"


def test_eight_hour_shift_is_allowed_for_a_rested_person(conn):
    sh = fat.shift(conn, shift_id(conn, "Agregat — dyżur techniczny (wieczór)"))
    chk = fat.check_assignment(conn, sh, pid(conn, "Wiktor Michalski"))
    assert chk["ok"], chk
    assert chk["projected"]["continuous_h"] <= config.MAX_CONTINUOUS_H


def test_unverified_certificate_does_not_count_as_skill(conn):
    sh = fat.shift(conn, shift_id(conn, "Punkt medyczny — noc"))
    chk = fat.check_assignment(conn, sh, pid(conn, "Julia Adamczyk"))
    assert "no_skill" in chk["violations"]


def test_taking_a_shift_cannot_break_a_later_shift(conn):
    # Maria is on tonight's medical shift; joining the afternoon one would make 10 h without a break.
    sh = fat.shift(conn, shift_id(conn, "Punkt medyczny — popołudnie"))
    chk = fat.check_assignment(conn, sh, pid(conn, "Maria Dąbrowska"))
    assert "later_shift" in chk["violations"]


def test_swap_moves_assignment_and_notifies(conn):
    sid = shift_id(conn, "Punkt medyczny — noc")
    anna, oleh = pid(conn, "Anna Kowalska"), pid(conn, "Ołeh Kowalenko")
    fat.swap(conn, sid, anna, oleh, staff(conn), "limit")
    assigned = {a["person_id"] for a in fat.shift(conn, sid)["assigned"]}
    assert oleh in assigned and anna not in assigned
    assert db.scalar(conn, "SELECT COUNT(*) FROM notifications WHERE person_id = ?", (oleh,)) >= 1


def test_ai_cannot_force_a_violating_assignment(conn):
    sid = shift_id(conn, "Punkt medyczny — rano")
    with pytest.raises(ServiceError):
        fat.assign(conn, sid, pid(conn, "Julia Adamczyk"), SYSTEM_ACTOR, force=True)


def test_fefo_transfer_and_expired_lots(conn):
    formula = db.scalar(conn, "SELECT id FROM items WHERE name = 'Mleko modyfikowane'")
    wh = db.scalar(conn, "SELECT id FROM warehouses WHERE name LIKE 'Magazyn Główny%'")
    site = db.scalar(conn, "SELECT id FROM sites WHERE name LIKE 'Schronienie B%'")
    soonest = db.row(conn, "SELECT * FROM stock_lots WHERE item_id = ? AND location_kind = 'warehouse' AND location_id = ?"
                           " ORDER BY expires_on LIMIT 1", (formula, wh))
    inv.transfer(conn, formula, 10, "warehouse", wh, "site", site, staff(conn))
    moved = db.row(conn, "SELECT * FROM stock_lots WHERE item_id = ? AND location_kind = 'site' AND location_id = ?",
                   (formula, site))
    assert moved["expires_on"] == soonest["expires_on"]  # earliest expiry went first
    food = db.scalar(conn, "SELECT id FROM items WHERE category = 'food' AND name LIKE 'Racje%'")
    site_a = db.scalar(conn, "SELECT id FROM sites WHERE name LIKE 'Schronienie A%'")
    usable = inv.on_hand(conn, food, "site", site_a)
    total = inv.on_hand(conn, food, "site", site_a, usable_only=False)
    assert total - usable == pytest.approx(10)  # the expired lot is not usable stock


def test_reservation_blocks_stock_and_fulfil_moves_it(conn):
    water = db.scalar(conn, "SELECT id FROM items WHERE category = 'water'")
    wh = db.scalar(conn, "SELECT id FROM warehouses WHERE name LIKE 'Magazyn OSP%'")
    site = db.scalar(conn, "SELECT id FROM sites WHERE name LIKE 'Schronienie A%'")
    before = inv.available(conn, water, "warehouse", wh)
    rid = inv.create_reservation(conn, water, 250, wh, staff(conn), site_id=site, priority=5)
    assert inv.available(conn, water, "warehouse", wh) == pytest.approx(before - 250)
    with pytest.raises(ServiceError):  # the rest cannot be over-promised
        inv.create_reservation(conn, water, before - 249, wh, staff(conn), site_id=site)
    site_before = inv.on_hand(conn, water, "site", site)
    inv.fulfill_reservation(conn, rid, staff(conn))
    assert inv.on_hand(conn, water, "site", site) == pytest.approx(site_before + 250)


def test_forecast_uses_the_pessimistic_rate(conn):
    site = db.scalar(conn, "SELECT id FROM sites WHERE name LIKE 'Schronienie A%'")
    water = next(f for f in inv.forecast_site(conn, site) if f["item"] == "Woda pitna")
    assert water["modelled_per_h"] == pytest.approx(3.0 * 118 / 24, abs=0.01)
    assert water["rate_per_h"] == max(water["modelled_per_h"], water["measured_per_h"])
    assert water["hours_left"] == pytest.approx(160 / water["rate_per_h"], abs=0.1)
    assert water["status"] == "critical"


def test_training_pass_grants_skill_with_expiry_and_ai_cannot_grant(conn):
    tr = db.scalar(conn, "SELECT id FROM trainings WHERE title LIKE 'Pierwsza pomoc%'")
    helena = pid(conn, "Helena Majewska")
    medic = staff(conn, "Maria Dąbrowska")
    with pytest.raises(ServiceError):
        ppl.mark_result(conn, tr, helena, "passed", SYSTEM_ACTOR)
    ppl.mark_result(conn, tr, helena, "passed", medic)
    fa = db.scalar(conn, "SELECT id FROM skills WHERE code = 'first_aid'")
    assert ppl.skill_level(conn, helena, fa) == 1
    assert db.scalar(conn, "SELECT expires_at FROM person_skills WHERE person_id = ? AND skill_id = ?", (helena, fa))


def test_certificate_verification_rules(conn):
    cert = db.row(conn, "SELECT * FROM certificates WHERE status = 'pending'")
    owner = {**ppl.get_person(conn, cert["person_id"]), "is_ai": False}
    with pytest.raises(ServiceError):
        ppl.verify_certificate(conn, cert["id"], True, owner)  # not staff, and own certificate
    ppl.verify_certificate(conn, cert["id"], True, staff(conn, "Maria Dąbrowska"))
    assert ppl.skill_level(conn, cert["person_id"], cert["skill_id"]) == 2


def test_volunteer_permissions(conn):
    vol = {**ppl.get_person(conn, pid(conn, "Kacper Mazur")), "is_ai": False}
    with pytest.raises(ServiceError):
        prj.assign_task(conn, 1, vol["id"], vol)
    tid = prj.create_task(conn, {"title": "Brak koców w sali 2", "severity": 5}, vol)
    assert prj.task(conn, tid)["severity"] == 3  # volunteers cannot raise severity above 3
    log_id = prj.record_occupancy(conn, db.scalar(conn, "SELECT id FROM sites LIMIT 1"), 50, vol, vulnerable=5)
    assert log_id


def test_task_priority_formula(conn):
    x = prj.task(conn, db.scalar(conn, "SELECT id FROM tasks WHERE title LIKE 'Dowieźć wodę%'"))
    import math
    wait = (db.utcnow() - db.parse_ts(x["created_at"])).total_seconds() / 60
    expected = 4 * 5 + 2 + min(5, wait / 15) + math.log2(119)
    assert x["priority"] == pytest.approx(expected, abs=0.15)


def test_env_example_is_a_clean_template():
    """The shared .env template: every line parses to a clean value, no key twice, the agreed models, and
    every setting the code reads is documented in it."""
    import re
    from pathlib import Path

    from lacznik import config
    root = Path(__file__).resolve().parents[1]
    path = root / ".env.example"
    pairs = config.parse_dotenv(path)
    keys = [k for k, _ in pairs]
    assert len(keys) == len(set(keys)), [k for k in keys if keys.count(k) > 1]
    values = dict(pairs)
    assert all("#" not in v for v in values.values()), values
    assert values["ZAI_API_KEY"] == "" and values["OPENROUTER_API_KEY"] == ""
    assert values["LLM_PLANNER"] == "zai:glm-5.2" and values["LLM_REPORTER"] == "zai:glm-5.2"
    assert values["LLM_VERIFIER_1"] == "openrouter:qwen/qwen3.8-27b"
    assert values["STT_CLOUD"] == "openrouter:google/gemini-3.1-flash-lite" and values["STT_LOCAL"] == "auto"
    assert "LLM_VERIFIER_2" not in values and "LACZNIK_MAX_AGENT_STEPS" not in values
    text = path.read_text(encoding="utf-8")
    used: set[str] = set()
    for p in (root / "lacznik").rglob("*.py"):
        used |= set(re.findall(r"""\b(?:env|env_int|env_float|_env|os\.environ\.get)\(\s*["']((?:LACZNIK|LLM|STT|OLLAMA|ZAI|OPENROUTER|CUSTOM|LMSTUDIO|LLAMACPP)_[A-Z0-9_]+)["']""",
                               p.read_text(encoding="utf-8")))
    used |= {"OLLAMA_BASE_URL", "OLLAMA_API_KEY", "ZAI_BASE_URL", "OPENROUTER_BASE_URL", "LMSTUDIO_BASE_URL",
             "LLAMACPP_BASE_URL", "CUSTOM_BASE_URL", "CUSTOM_API_KEY", "LLM_OFFLINE_MODEL", "LLM_OFFLINE_VERIFIER",
             "LLM_VERIFIER_1", "LLM_REPORTER"}
    undocumented = sorted(k for k in used if k not in text)
    assert not undocumented, undocumented
