"""Storage for Heroku. Uses a real Postgres if TEST_DATABASE_URL is set, else an in-memory stand-in."""
import os

import pandas as pd
import pytest

from intraday import dhan, dhan_auth, store
from intraday.dhan import DhanError


@pytest.fixture
def db(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for k in ("DHAN_CLIENT_ID", "DHAN_ACCESS_TOKEN", "DHAN_TOKEN_ISSUED", "DHAN_PIN", "DHAN_TOTP_SECRET"):
        monkeypatch.delenv(k, raising=False)
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        monkeypatch.setenv("DATABASE_URL", url)
        store._conn = None
        store._db().execute("DELETE FROM kv")
    else:
        monkeypatch.setenv("DATABASE_URL", "postgres://fake")
        kv = {}
        monkeypatch.setattr(store, "get", kv.get)
        monkeypatch.setattr(store, "put", kv.__setitem__)
    yield
    store._conn = None


def test_journal_and_emailed_round_trip(db):
    assert store.read_journal() is None and store.read_emailed() == set()
    store.write_journal(pd.DataFrame({"symbol": ["INFY"], "net_pnl": [-1113.07]}))
    store.add_emailed("summary|2026-12-01"); store.add_emailed("summary|2026-12-02")
    assert store.read_journal()["net_pnl"].tolist() == [-1113.07]
    assert store.read_emailed() == {"summary|2026-12-01", "summary|2026-12-02"}
    assert not os.path.exists("paper")                                # nothing written to disk


def test_token_lives_in_db(db, monkeypatch):
    monkeypatch.setenv("DHAN_CLIENT_ID", "111")
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", "pasted")                 # a Heroku config var
    seen = []
    monkeypatch.setattr(dhan_auth, "renew", lambda cid, tok: seen.append(tok) or f"r{len(seen)}")
    assert "renewed" in dhan_auth.refresh()
    assert seen == ["pasted"] and store.get("dhan_token") == "r1" and not os.path.exists(".env")
    assert "no refresh needed" in dhan_auth.refresh()
    assert dhan.DhanClient(cache_dir="c").access_token == "r1"       # paper_trade picks up the saved one
    dhan_auth.refresh(force=True)
    assert seen[-1] == "r1" and store.get("dhan_token") == "r2"      # renews the saved token, not the stale config var

    # token lapsed, user sets a new config var: saved one fails, the new one works
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", "fresh")
    def renew(cid, tok):
        if tok != "fresh":
            raise DhanError("expired")
        return "r3"
    monkeypatch.setattr(dhan_auth, "renew", renew)
    assert "renewed" in dhan_auth.refresh(force=True) and store.get("dhan_token") == "r3"
