"""Send paper-trading days to the Google Sheet (see google_sheet/README.md).

  python3 sync_sheet.py --test        # write a sample day dated 2000-01-03 to check the setup
  python3 sync_sheet.py               # backfill: every date in the paper journal, one row per strategy
  python3 sync_sheet.py --date 2026-12-08

paper_trade.py already updates the sheet after each day; use this for past days
or after setting the sheet up. Re-sending a date replaces its rows
(for that strategy), but keeps the bias, watchlist, status and note the sheet already has (needs the current Code.gs).
"""
import argparse
import os
import sys

import pandas as pd

from intraday import gsheet, store
from intraday.config import Config
from intraday.strategies import DEFAULT


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date")
    ap.add_argument("--test", action="store_true")
    a = ap.parse_args()
    if not gsheet.configured():
        sys.exit("GSHEET_URL is not set in .env (see google_sheet/README.md).")
    cap = Config().capital
    if a.test:
        t = pd.DataFrame([{"symbol": "TEST", "side": "BUY", "entry_time": "2000-01-03 09:40", "entry": 100,
                           "initial_stop": 99, "qty": 10, "exit_time": "2000-01-03 10:30", "avg_exit": 101.5,
                           "exit_reason": "T2", "gross_pnl": 15, "costs": 2, "net_pnl": 13, "r_multiple": 1.3}])
        ok = gsheet.push(gsheet.day_payload("2000-01-03", "Test row (delete me)", "NEUTRAL", ["TEST"], t))
        sys.exit(0 if ok else 1)
    j = store.read_journal()
    if j is None or j.empty:
        sys.exit("The paper journal is empty, nothing to send.")
    j["date"] = pd.to_datetime(j["entry_time"]).dt.date.astype(str)
    j["setup"] = j["setup"] if "setup" in j else DEFAULT
    pairs = sorted(set(zip(j["date"], j["setup"])))
    if a.date:
        pairs = [p for p in pairs if p[0] == a.date] or [(a.date, os.environ.get("STRATEGY") or DEFAULT)]
    for d, strategy in pairs:
        mine = j[j["setup"] == strategy]
        upto = mine[mine["date"] <= d]
        day = mine[mine["date"] == d]
        status = "Traded" if not day.empty else "No trades"
        p = gsheet.day_payload(d, status, trades=day, journal=upto, capital=cap,
                               note="backfilled from the journal", strategy=strategy)
        # The journal doesn't have these, so a row that is already in the sheet keeps its own.
        p["keep"] = ["status", "bias", "watchlist", "open_at_end", "daily_limit_hit", "note"]
        gsheet.push(p)


if __name__ == "__main__":
    main()
