"""Write each paper-trading day to a Google Sheet, one row per date.

No Google API keys or service accounts: the sheet runs a tiny Apps Script web app
(google_sheet/Code.gs) and this module POSTs the day's data to it. Setup steps are
in google_sheet/README.md. Settings (in .env, or Heroku config vars):

    GSHEET_URL=https://script.google.com/macros/s/.../exec
    GSHEET_SECRET=any-long-random-text      # must match SECRET in the script's properties

The sheet gets two tabs, both updated in place (re-running a date replaces that strategy's rows):
    Daily   date, status, bias, watchlist, trades, wins, losses, P&L, running totals
    Trades  every paper trade with entry, stop, exit, reason, P&L and R
If the sheet can't be reached, paper trading carries on and the error is printed.
"""
import json
import math
import os
import urllib.error
import urllib.request
from datetime import datetime

import pandas as pd

from .dhan import load_env
from .journal import summary_stats

TRADE_COLS = ["date", "symbol", "side", "score", "entry_time", "entry", "initial_stop", "qty",
              "exit_time", "avg_exit", "exit_reason", "t1_hit", "gross_pnl", "costs", "net_pnl",
              "r_multiple", "notes", "strategy"]


def configured() -> bool:
    load_env()
    return bool(os.environ.get("GSHEET_URL"))


def _clean(v):
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return ""
    if isinstance(v, (pd.Timestamp, datetime)):
        return v.strftime("%Y-%m-%d %H:%M")
    if hasattr(v, "item"):                       # numpy scalars
        return _clean(v.item())
    return v


def day_payload(day, status: str, bias: str = "", watchlist=None, trades: pd.DataFrame = None,
                open_positions=None, halted: bool = False, journal: pd.DataFrame = None,
                capital: float = None, note: str = "", strategy: str = "orb") -> dict:
    t = trades if trades is not None and not trades.empty else pd.DataFrame(columns=TRADE_COLS)
    pnl = t["net_pnl"].astype(float) if not t.empty else pd.Series(dtype=float)
    js = summary_stats(journal, capital) if journal is not None and not journal.empty else {"trades": 0}
    row = {
        "date": str(pd.Timestamp(day).date()),
        "status": status,
        "bias": bias or "",
        "watchlist": ", ".join(getattr(c, "symbol", str(c)) for c in (watchlist or [])),
        "trades": int(len(t)),
        "wins": int((pnl > 0).sum()),
        "losses": int((pnl <= 0).sum()),
        "gross_pnl": round(float(t["gross_pnl"].astype(float).sum()), 2) if not t.empty else 0,
        "costs": round(float(t["costs"].astype(float).sum()), 2) if not t.empty else 0,
        "net_pnl": round(float(pnl.sum()), 2) if not t.empty else 0,
        "r_total": round(float(t["r_multiple"].astype(float).sum()), 2) if not t.empty else 0,
        "open_at_end": len(open_positions or []),
        "daily_limit_hit": "yes" if halted else "",
        "total_trades": js.get("trades", 0),
        "total_net_pnl": js.get("total_net_pnl", 0),
        "win_rate_pct": js.get("win_rate_pct", ""),
        "expectancy_rs": js.get("expectancy_rs", ""),
        "note": note,
        "updated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "strategy": strategy,
    }
    rows = [{c: _clean(r.get(c, "")) for c in TRADE_COLS} for r in t.to_dict("records")]
    for r in rows:
        r["date"], r["strategy"] = row["date"], strategy
    return {"day": {k: _clean(v) for k, v in row.items()}, "trades": rows}


def push(payload: dict, verbose: bool = True) -> bool:
    if not configured():
        return False
    body = dict(payload, secret=os.environ.get("GSHEET_SECRET", ""))
    req = urllib.request.Request(os.environ["GSHEET_URL"], data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:      # Apps Script answers via a redirect; urllib follows it
            ans = json.loads(r.read().decode() or "{}")
        if not ans.get("ok"):
            raise RuntimeError(ans.get("error", "no ok in reply"))
        if verbose:
            print(f"  Google Sheet updated: {payload['day']['date']} ({payload['day']['status']}, "
                  f"{len(payload['trades'])} trades)")
        return True
    except Exception as ex:                                      # never let the sheet stop paper trading
        print(f"  Google Sheet update failed ({ex})")
        return False
