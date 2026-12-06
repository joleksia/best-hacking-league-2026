"""Shared test setup. Production loads all 87,806 PSP points (shelters_poland.csv.gz, ~0.4 s per new database);
tests use the 302-point Warsaw file so the suite stays fast. test_shelters.py checks the full file explicitly."""
import pytest

from v2 import db


@pytest.fixture(autouse=True)
def _small_shelter_file(monkeypatch):
    monkeypatch.setattr(db, "SHELTERS", db.SHELTERS_FALLBACK)
    monkeypatch.setenv("LACZNIK_NET_CHECK", "0")            # no real network probes in tests (test_offline.py fakes them)
