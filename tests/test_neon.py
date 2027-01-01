"""Neon support: reconnecting after a dropped connection, and moving the data.
The database tests need a real Postgres: set TEST_DATABASE_URL (they use and clear its kv table,
and create a second database next to it). Heroku is always faked."""
import os
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit, urlunsplit

import pytest

import migrate_to_neon as mig
from intraday import store

URL = os.environ.get("TEST_DATABASE_URL")
real = pytest.mark.skipif(not URL, reason="needs TEST_DATABASE_URL")


class Lost(Exception):
    pass


@pytest.fixture
def flaky(monkeypatch):
    """A stand-in psycopg whose statements fail `n` times with a lost connection."""
    state = SimpleNamespace(fail=0, connects=[], waits=[])

    class Conn:
        closed = False
        def close(self): self.closed = True
        def execute(self, sql, params=None):
            if not sql.startswith("CREATE") and state.fail:
                state.fail -= 1
                raise Lost("terminating connection")
            return SimpleNamespace(fetchone=lambda: ("v",))

    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(
        OperationalError=Lost, connect=lambda url, **kw: state.connects.append((url, kw)) or Conn()))
    monkeypatch.setattr(store, "_conn", None)
    monkeypatch.setattr(store.time, "sleep", state.waits.append)
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@h/db")
    monkeypatch.delenv("PGSSLMODE", raising=False)
    return state


def test_lost_connection_is_reopened(flaky):
    assert store.get("k") == "v" and len(flaky.connects) == 1
    flaky.fail = 2
    assert store.get("k") == "v" and len(flaky.connects) == 3 and flaky.waits == [1, 3]
    flaky.fail = 99
    with pytest.raises(Lost):
        store.put("k", "v")


def test_connection_is_always_encrypted(flaky, monkeypatch):
    store.get("k")
    assert flaky.connects[-1][0].startswith("postgresql://") and flaky.connects[-1][1]["sslmode"] == "require"
    monkeypatch.setattr(store, "_conn", None)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h/db?sslmode=verify-full")
    store.get("k")
    assert "sslmode" not in flaky.connects[-1][1]                 # the URL's stricter setting is kept


def test_same_database():
    a = "postgresql://u:p@ep-x.neon.tech/db?sslmode=require"
    assert mig.same_database(a, "postgres://u:p@ep-x-pooler.neon.tech:5432/db")
    assert not mig.same_database(a, "postgres://u:p@ec2.amazonaws.com/db")


@pytest.fixture
def dbs():
    """(old, new) empty databases and their URLs."""
    p = urlsplit(URL)
    new_url = urlunsplit(p._replace(path="/neon_test"))
    old = store.connect(URL)
    old.execute("DROP DATABASE IF EXISTS neon_test"); old.execute("CREATE DATABASE neon_test")
    new = store.connect(new_url)
    old.execute("DELETE FROM kv")
    yield SimpleNamespace(old=old, new=new, old_url=URL, new_url=new_url)
    new.close(); old.execute("DELETE FROM kv"); old.close()


def fill(conn, **kv):
    for k, v in kv.items():
        conn.execute("INSERT INTO kv (key, value) VALUES (%s, %s) ON CONFLICT (key) "
                     "DO UPDATE SET value = EXCLUDED.value, updated = now()", (k, v))


@real
def test_real_server_drops_the_connection(dbs, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", URL)
    monkeypatch.setattr(store, "_conn", None)
    store.put("journal_csv", "a")
    dbs.old.execute("SELECT pg_terminate_backend(%s)", (store._conn.info.backend_pid,))
    store.put("journal_csv", "b")
    assert store.get("journal_csv") == "b"
    store._conn.close()


@real
def test_copy(dbs):
    with pytest.raises(RuntimeError, match="no data"):
        mig.copy(dbs.old, dbs.new)
    fill(dbs.old, dhan_token="t1", journal_csv="symbol,notes\nM&M,\"a, ₹1\"\n")
    mig.copy(dbs.old, dbs.new)
    assert mig.read_all(dbs.new) == mig.read_all(dbs.old)        # values and times
    fill(dbs.old, dhan_token="t2")
    mig.copy(dbs.old, dbs.new)                                   # a later copy brings newer values over
    assert mig.read_all(dbs.new)["dhan_token"][0] == "t2"
    fill(dbs.new, dhan_token="t3")
    with pytest.raises(RuntimeError, match="newer"):             # but never replaces newer ones
        mig.copy(dbs.old, dbs.new)
    assert mig.read_all(dbs.new)["dhan_token"][0] == "t3"


@real
@pytest.mark.parametrize("args, fail, ok", [([], None, True), (["--switch"], None, True), (["--switch"], "config:set", False)])
def test_command(dbs, monkeypatch, tmp_path, capsys, args, fail, ok):
    monkeypatch.chdir(tmp_path)
    fill(dbs.old, dhan_token="SECRET-TOKEN")
    calls = []

    def run(cmd, **kw):
        calls.append(cmd[1:])
        out = dbs.old_url if cmd[1] == "config:get" else ""
        return SimpleNamespace(returncode=int(cmd[1] == fail), stdout=out, stderr="boom")

    monkeypatch.setattr(mig.subprocess, "run", run)
    monkeypatch.setenv("NEON_DATABASE_URL", dbs.new_url)
    monkeypatch.setattr(sys, "argv", ["migrate_to_neon.py", "--app", "myapp", *args])
    if ok:
        mig.main()
    else:
        with pytest.raises(SystemExit) as e:
            mig.main()
        assert "NO database" in str(e.value) and dbs.new_url not in str(e.value)
    out = capsys.readouterr().out
    assert "SECRET-TOKEN" not in out and dbs.new_url not in out and "dhan_token" in out
    assert mig.read_all(dbs.new)["dhan_token"][0] == "SECRET-TOKEN"
    changes = [c for c in calls if c[0] in ("addons:attach", "addons:detach", "config:set")]
    assert changes == ([["addons:attach", "myapp::DATABASE", "--as", "OLD_HEROKU_DB", "-a", "myapp"],
                        ["addons:detach", "DATABASE", "-a", "myapp"],
                        ["config:set", f"DATABASE_URL={dbs.new_url}", "-a", "myapp"]] if args else [])
