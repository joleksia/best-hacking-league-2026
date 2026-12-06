"""Project report: PDF + CSV zip, and a summary whose every sentence cites real log entries."""
import csv
import io
import json
import zipfile
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from v2 import clock, db, reports, seed
from v2.ai import llm
from v2.web.app import create_app

NOW = datetime(2026, 12, 6, 12, 0, 0)


@pytest.fixture
def env(tmp_path):
    clock.set_now(NOW)
    path = tmp_path / "r.db"
    conn = db.connect(path)
    ids = seed.seed(conn, NOW)
    client = TestClient(create_app(path, run_autopilot=False))
    yield client, conn, ids
    clock.set_now(None)


def _log_ids(conn) -> set[int]:
    return {r[0] for r in conn.execute("SELECT id FROM log")}


def test_rule_summary_cites_only_real_entries(env, monkeypatch):
    _, conn, ids = env
    monkeypatch.setattr(llm, "available", lambda role: False)
    d, summ = reports.build(conn, ids["incident"], "pl")
    assert summ["method"] == "rules" and len(summ["sentences"]) >= 3
    real = _log_ids(conn)
    assert all(s["cites"] and set(s["cites"]) <= real for s in summ["sentences"])
    text = " ".join(s["text"] for s in summ["sentences"])
    assert "Powódź Nysa" in text and "Marta Nowak" in text            # the 125 % volunteer is named


def test_model_summary_is_checked_by_code(env, monkeypatch):
    _, conn, ids = env
    real = sorted(_log_ids(conn))
    seen = {}

    def fake_chat(role, messages, **kw):
        seen["system"] = messages[0]["content"]
        out = {"sentences": [
            {"text": "Akcja trwa.", "cites": [real[0]]},
            {"text": "Zdanie z wymyślonym wpisem.", "cites": [99999]},           # invented id: dropped
            {"text": "Częściowo poprawne.", "cites": [f"#{real[-1]}", 88888]},  # keeps only the real one
            {"text": "Bez cytatu.", "cites": []},                               # dropped
        ]}
        return llm.Completion(json.dumps(out), [], "fake-glm", 1)

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(llm, "available", lambda role: True)
    d, summ = reports.build(conn, ids["incident"], "pl")
    assert summ["method"] == "model" and summ["model"] == "fake-glm" and summ["dropped"] == 2
    assert summ["sentences"] == [{"text": "Akcja trwa.", "cites": [real[0]]},
                                 {"text": "Częściowo poprawne.", "cites": [real[-1]]}]
    assert f"[{real[0]}]" in seen["system"] and "Powódź Nysa" in seen["system"]      # facts and entries were given
    assert reports.summary_lines(summ)[0] == f"Akcja trwa. [#{real[0]}]"


def test_model_with_no_valid_citation_falls_back_to_code(env, monkeypatch):
    _, conn, ids = env
    monkeypatch.setattr(llm, "chat", lambda role, m, **kw: llm.Completion(
        json.dumps({"sentences": [{"text": "x", "cites": [123456]}]}), [], "fake", 1))
    monkeypatch.setattr(llm, "available", lambda role: True)
    _, summ = reports.build(conn, ids["incident"], "en")
    assert summ["method"] == "rules" and summ["sentences"]


def test_pdf_and_csv_downloads(env, monkeypatch):
    client, conn, ids = env
    monkeypatch.setattr(llm, "available", lambda role: False)
    client.post("/login", data={"person_id": ids["ewa"], "pin": "1234"})
    page = client.get(f"/projects/{ids['incident']}").text
    assert f"/projects/{ids['incident']}/report.pdf" in page and "Raport PDF" in page
    r = client.get(f"/projects/{ids['incident']}/report.pdf")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert r.content[:5] == b"%PDF-" and len(r.content) > 5000
    assert "attachment" in r.headers["content-disposition"]
    r = client.get(f"/projects/{ids['incident']}/report.zip")
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert set(z.namelist()) == {"summary.csv", "tasks.csv", "people.csv", "stock.csv", "victims.csv", "log.csv"}
    log_ids = {int(row["id"]) for row in csv.DictReader(io.StringIO(z.read("log.csv").decode("utf-8-sig")))}
    for row in csv.DictReader(io.StringIO(z.read("summary.csv").decode("utf-8-sig"))):
        assert {int(c.lstrip("#")) for c in row["cites"].split()} <= log_ids     # every citation is in the export
    assert "Marta Nowak" in z.read("people.csv").decode("utf-8-sig")
    assert client.get("/projects/99999/report.pdf").status_code == 404


def test_report_pdf_in_english_and_ukrainian(env, monkeypatch):
    _, conn, ids = env
    monkeypatch.setattr(llm, "available", lambda role: False)
    for lang in ("en", "uk"):
        d, summ = reports.build(conn, ids["incident"], lang)
        assert reports.pdf(d, summ, lang)[:5] == b"%PDF-"


def test_volunteers_cannot_download_reports(env):
    client, _, ids = env
    client.post("/login", data={"person_id": ids["anna"], "pin": "1234"})
    r = client.get(f"/projects/{ids['incident']}/report.pdf", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/me"
