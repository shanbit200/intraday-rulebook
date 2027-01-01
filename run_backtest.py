"""Run the backtest.

  python run_backtest.py --synthetic                       # no data needed, checks the code
  python run_backtest.py --yahoo RELIANCE TCS INFY ...     # free, last ~60 days of 5-min bars
  python run_backtest.py --dhan --from 2025-12-01 --to 2026-11-27   # Dhan data (needs .env credentials)
  python run_backtest.py --dhan RELIANCE SBIN --from 2026-06-01      # Dhan, your own symbols
  python run_backtest.py --dhan --universe data/universe.txt         # one symbol per line
  python run_backtest.py --csv data/bars.csv [--meta data/meta.csv] [--news data/news.csv]
                         [--events data/events.csv] [--bias data/gift_nifty.csv] [--index data/nifty.csv]

Add to any of these:
  --strategy vwap_pullback     which strategy to test (default: orb); see --list-strategies
  --compare                    test every strategy on the same data, side by side

Results are written to --out (default: results/). --compare writes comparison.csv there
and each strategy's files to a folder of its own.
"""
import argparse
import os
from datetime import timedelta

import pandas as pd

from intraday import Backtester
from intraday.compare import compare, compare_report
from intraday.data import (load_bias_series, load_csv, load_date_flags, load_meta, load_yfinance,
                           synthetic_market)
from intraday.strategies import DEFAULT, STRATEGIES, ListStrategies, strategy_config

NIFTY_200_SAMPLE = ["RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "TCS", "SBIN", "AXISBANK", "KOTAKBANK",
                    "LT", "BHARTIARTL", "ITC", "HINDUNILVR", "BAJFINANCE", "MARUTI", "TATAMOTORS", "M&M",
                    "SUNPHARMA", "TATASTEEL", "JSWSTEEL", "HINDALCO", "ADANIENT", "ADANIPORTS", "NTPC",
                    "POWERGRID", "ONGC", "COALINDIA", "WIPRO", "HCLTECH", "TECHM", "DLF", "BEL", "HAL",
                    "TRENT", "INDUSINDBK", "BANKBARODA", "PNB", "CANBK", "VEDL", "TATAPOWER", "IRFC"]


def load_universe(path):
    return [l.strip().upper() for l in open(path) if l.strip() and not l.startswith("#")]


def write_results(res, out) -> str:
    os.makedirs(out, exist_ok=True)
    res.trades.to_csv(os.path.join(out, "trades.csv"), index=False)
    res.days.to_csv(os.path.join(out, "days.csv"), index=False)
    res.weekly.to_csv(os.path.join(out, "weekly.csv"), index=False)
    res.equity.to_csv(os.path.join(out, "equity.csv"))
    report = res.report()
    with open(os.path.join(out, "summary.txt"), "w") as f:
        f.write(report + "\n")
    return report


def main():
    ap = argparse.ArgumentParser()
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--synthetic", action="store_true")
    src.add_argument("--yahoo", nargs="*", help="NSE symbols (no .NS); empty = a 40-stock sample")
    src.add_argument("--csv", help="CSV file or folder of 5-min bars")
    src.add_argument("--dhan", nargs="*", help="NSE symbols via Dhan; empty = --universe or a 40-stock sample")
    ap.add_argument("--universe", help="text file of NSE symbols, one per line")
    ap.add_argument("--from", dest="start", help="YYYY-MM-DD (Dhan default: 1 year ago)")
    ap.add_argument("--to", dest="end", help="YYYY-MM-DD (Dhan default: yesterday)")
    ap.add_argument("--meta"); ap.add_argument("--news"); ap.add_argument("--events")
    ap.add_argument("--bias", help="CSV date,change_pct (GIFT Nifty)")
    ap.add_argument("--index", help="CSV of Nifty 5-min bars, used for bias if --bias is not given")
    ap.add_argument("--capital", type=float, default=100_000)
    ap.add_argument("--compound", action="store_true")
    ap.add_argument("--no-costs", action="store_true")
    ap.add_argument("--out", default="results")
    which = ap.add_mutually_exclusive_group()
    which.add_argument("--strategy", choices=list(STRATEGIES), default=DEFAULT)
    which.add_argument("--compare", action="store_true", help="test every strategy on the same data")
    ap.add_argument("--list-strategies", action=ListStrategies)
    a = ap.parse_args()

    settings = dict(capital=a.capital, include_costs=not a.no_costs)
    cfg = strategy_config(a.strategy, **settings)
    meta, index_bars, daily = load_meta(a.meta), None, None
    run_from, run_to = a.start, a.end
    if a.synthetic:
        bars, index_bars, meta = synthetic_market()
    elif a.yahoo is not None:
        syms = a.yahoo or NIFTY_200_SAMPLE
        bars = load_yfinance(syms, period="60d", interval="5m")
        daily = load_yfinance(syms, period="2y", interval="1d")          # longer history for ATR/avg volume
        daily = {s: daily[s] for s in bars if s in daily}
        index_bars = load_yfinance(["^NSEI"], period="60d", interval="5m").get("^NSEI")
        print(f"Loaded {len(bars)} symbols from Yahoo")
    elif a.dhan is not None:
        from intraday.dhan import DhanClient
        client = DhanClient()
        syms = a.dhan or (load_universe(a.universe) if a.universe else NIFTY_200_SAMPLE)
        end = pd.Timestamp(a.end) if a.end else pd.Timestamp.now().normalize() - timedelta(days=1)
        start = pd.Timestamp(a.start) if a.start else end - timedelta(days=365)
        warm = start - timedelta(days=45)               # warm-up for EMAs, average volume, RVOL
        print(f"Downloading {len(syms)} symbols from Dhan, {warm.date()} to {end.date()} (cached in data/cache/dhan) ...")
        bars = client.load_intraday(syms, warm, end)
        daily = client.load_daily(list(bars), warm - timedelta(days=60), end)
        try:
            index_bars = client.intraday("NIFTY", warm, end)
        except Exception as e:
            print(f"  NIFTY index unavailable ({e}); bias will use the universe's median gap")
        run_from, run_to = str(start.date()), str(end.date())
    else:
        bars = load_csv(a.csv)
        if a.index:
            index_bars = next(iter(load_csv(a.index).values()))

    bt = Backtester(bars, cfg, daily=daily, meta=meta, index_bars=index_bars,
                    bias_series=load_bias_series(a.bias), news=load_date_flags(a.news),
                    events=load_date_flags(a.events), compound=a.compound)
    if a.compare:
        table, results = compare(bt, run_from, run_to, **settings)
        for name, res in results.items():
            write_results(res, os.path.join(a.out, name))
        table.to_csv(os.path.join(a.out, "comparison.csv"), index=False)
        print(compare_report(table))
        print(f"\nWrote comparison.csv and a folder per strategy to {a.out}/")
        return
    print(write_results(bt.run(start=run_from, end=run_to), a.out))
    print(f"\nWrote trades.csv, days.csv, weekly.csv, equity.csv, summary.txt to {a.out}/")


if __name__ == "__main__":
    main()
