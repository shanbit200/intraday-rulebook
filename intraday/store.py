"""Where the few things that must survive between runs are kept.

On your Mac they are plain files (paper/journal.csv, paper/emailed.txt, .env).
On Heroku the disk is wiped at least once a day, so when DATABASE_URL is set
(by Heroku Postgres, or to a Neon database, see HEROKU.md) they go into one small Postgres table instead:

    kv(key text primary key, value text, updated timestamptz)

Keys used: dhan_token, dhan_token_issued, journal_csv, emailed.
"""
import io
import os
import time
from typing import Optional

import pandas as pd

OUT = "paper"
_conn = None


def using_db() -> bool:
    return bool(os.environ.get("DATABASE_URL"))


def connect(url: str):
    """Open a Postgres database and make sure the table is there."""
    import psycopg                                       # only needed with a database
    url = url.replace("postgres://", "postgresql://", 1)
    # keep the URL's own sslmode if it has one; never fall back to an unencrypted connection
    ssl = {} if "sslmode=" in url else {"sslmode": os.environ.get("PGSSLMODE", "require")}
    conn = psycopg.connect(url, autocommit=True, connect_timeout=15, **ssl)
    conn.execute("CREATE TABLE IF NOT EXISTS kv (key text PRIMARY KEY, value text NOT NULL, "
                 "updated timestamptz NOT NULL DEFAULT now())")
    return conn


def _db():
    global _conn
    if _conn is None or _conn.closed:
        _conn = connect(os.environ["DATABASE_URL"])
    return _conn


def _execute(sql: str, params: tuple):
    """Run a statement, reconnecting if the connection was lost. Neon pauses an idle database
    and drops its connections, and a trading day has hours between saves. Running a statement
    twice is harmless here: they only read, or set a key to a value."""
    global _conn
    import psycopg
    for wait in (1, 3, None):
        try:
            return _db().execute(sql, params)
        except psycopg.OperationalError:
            if _conn is not None:
                _conn.close()
            _conn = None
            if wait is None:
                raise
            time.sleep(wait)


def get(key: str) -> Optional[str]:
    row = _execute("SELECT value FROM kv WHERE key = %s", (key,)).fetchone()
    return row[0] if row else None


def put(key: str, value: str) -> None:
    _execute("INSERT INTO kv (key, value) VALUES (%s, %s) ON CONFLICT (key) "
             "DO UPDATE SET value = EXCLUDED.value, updated = now()", (key, value))


# ---- journal (every closed paper trade, kept across days) ----
def read_journal(strategy: Optional[str] = None) -> Optional[pd.DataFrame]:
    """The whole journal, or one strategy's trades. None if there is nothing."""
    df = _read_journal()
    if df is not None and "setup" in df:
        # trades from before strategies were selectable say "ORB"
        df["setup"] = df["setup"].fillna("orb").astype(str).str.lower()
        if strategy:
            df = df[df["setup"] == strategy]
    return None if strategy and df is not None and df.empty else df


def _read_journal() -> Optional[pd.DataFrame]:
    if using_db():
        txt = get("journal_csv")
        return pd.read_csv(io.StringIO(txt)) if txt else None
    jp = os.path.join(OUT, "journal.csv")
    return pd.read_csv(jp) if os.path.exists(jp) else None


def write_journal(df: pd.DataFrame) -> None:
    if using_db():
        put("journal_csv", df.to_csv(index=False))
    else:
        os.makedirs(OUT, exist_ok=True)
        df.to_csv(os.path.join(OUT, "journal.csv"), index=False)


# ---- which emails were already sent (so restarts don't resend) ----
def read_emailed() -> set:
    if using_db():
        return set((get("emailed") or "").split("\n")) - {""}
    p = os.path.join(OUT, "emailed.txt")
    return set(open(p).read().split("\n")) - {""} if os.path.exists(p) else set()


def add_emailed(key: str) -> None:
    if using_db():
        put("emailed", "\n".join(sorted(read_emailed() | {key})))
    else:
        os.makedirs(OUT, exist_ok=True)
        with open(os.path.join(OUT, "emailed.txt"), "a") as f:
            f.write(key + "\n")
