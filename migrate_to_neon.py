"""Copy the Heroku app's data (Dhan token, journal, sent emails) from Heroku Postgres to Neon.

  .venv/bin/python migrate_to_neon.py             # copy and check; the app keeps using its old database
  .venv/bin/python migrate_to_neon.py --switch    # copy, check, then point the app at Neon

Needs the Heroku CLI (logged in) and NEON_DATABASE_URL in .env. See HEROKU.md.
Run it when the app is idle. It only reads the old database, and never prints values.
"""
import argparse
import os
import subprocess
import sys
from urllib.parse import urlsplit

from intraday.dhan import load_env
from intraday.store import connect

OLD = "OLD_HEROKU_DB"


def heroku(*args) -> str:
    """Run a Heroku command. Errors name the command only: arguments can contain the password."""
    try:
        r = subprocess.run(["heroku", *args], capture_output=True, text=True)
    except FileNotFoundError:
        sys.exit("Install the Heroku CLI first: brew install heroku/brew/heroku")
    if r.returncode:
        raise RuntimeError(f"heroku {args[0]} failed: {r.stderr.strip()[-300:]}")
    return r.stdout.strip()


def same_database(a: str, b: str) -> bool:
    def key(u):
        p = urlsplit(u)
        return (p.hostname or "").replace("-pooler", ""), p.port or 5432, p.path
    return key(a) == key(b)


def read_all(conn) -> dict:
    return {k: (v, t) for k, v, t in conn.execute("SELECT key, value, updated FROM kv")}


def copy(source, target) -> dict:
    """Copy every row in one transaction, then read it back. Refuses to replace newer data."""
    rows, there = read_all(source), read_all(target)
    if not rows:
        raise RuntimeError("the old database has no data; nothing was copied")
    newer = [k for k, (v, t) in there.items() if k not in rows or (v != rows[k][0] and t > rows[k][1])]
    if newer:
        raise RuntimeError(f"Neon already has newer or extra data ({', '.join(sorted(newer))}); nothing was copied")
    with target.transaction():
        for k, (v, t) in rows.items():
            target.execute("INSERT INTO kv (key, value, updated) VALUES (%s, %s, %s) ON CONFLICT (key) "
                           "DO UPDATE SET value = EXCLUDED.value, updated = EXCLUDED.updated", (k, v, t))
    if read_all(target) != rows or read_all(source) != rows:
        raise RuntimeError("the two databases differ after copying; is the app running? Try again when it is idle")
    return rows


def switch(app: str, neon: str) -> None:
    """Heroku owns DATABASE_URL while its database is attached under that name, so keep that
    database under another name, free the setting, then set it to Neon."""
    if f"{OLD}_URL" not in heroku("config", "--shell", "-a", app):
        heroku("addons:attach", f"{app}::DATABASE", "--as", OLD, "-a", app)
    heroku("addons:detach", "DATABASE", "-a", app)
    try:
        heroku("config:set", f"DATABASE_URL={neon}", "-a", app)
    except RuntimeError as e:
        raise RuntimeError(f"{e}\nThe app has NO database now. Run `bash deploy_heroku.sh {app}` to set Neon, or go "
                           f"back with: heroku addons:attach {app}::{OLD} --as DATABASE -a {app}") from None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--app", default="intraday-rulebook-paper")
    ap.add_argument("--switch", action="store_true", help="after a checked copy, point the app at Neon")
    a = ap.parse_args()
    load_env()
    neon = os.environ.get("NEON_DATABASE_URL", "")
    if not neon:
        sys.exit("NEON_DATABASE_URL is not set in .env (see HEROKU.md).")
    try:
        old = heroku("config:get", "DATABASE_URL", "-a", a.app)
        if not old:
            sys.exit(f"{a.app} has no database, so there is nothing to copy. Run: bash deploy_heroku.sh {a.app}")
        if same_database(old, neon):
            sys.exit(f"{a.app} already uses Neon; nothing to do.")
        with connect(old) as source, connect(neon) as target:
            rows = copy(source, target)
        print(f"Copied and checked {len(rows)} items: {', '.join(sorted(rows))}")
        if a.switch:
            switch(a.app, neon)
            print(f"{a.app} now uses Neon. The old database is still attached as {OLD}.")
        else:
            print(f"{a.app} still uses its old database. Add --switch to move it to Neon.")
    except Exception as e:
        sys.exit(f"Stopped: {e}")


if __name__ == "__main__":
    main()
