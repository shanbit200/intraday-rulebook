"""Live helper for paper trading. Prints, never places orders.

  # 8:30-9:15 AM: build today's watchlist with key levels
  python scan_today.py premarket --gift 0.6 [--news RELIANCE TCS] [--meta data/meta.csv]

  # after 9:30 AM, re-run every 5 minutes: opening range, RVOL and entry signals
  python scan_today.py live --gift 0.6 --symbols RELIANCE TCS INFY

Data comes from Yahoo Finance (pip install yfinance), which can lag by a few
minutes. --gift is GIFT Nifty's % change vs Nifty's previous close.
"""
import argparse
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from intraday import Config
from intraday.data import load_meta, load_yfinance
from intraday.indicators import atr, ema, session_vwap
from intraday.premarket import (StockMeta, build_candidate, build_watchlist, market_bias,
                                sector_trends_from_gaps)
from intraday.risk import choose_stop, position_size, targets
from intraday.signals import BarContext, entry_signal, opening_range, skip_reason
from run_backtest import NIFTY_200_SAMPLE


def premarket(a, cfg):
    bias = market_bias(a.gift, cfg)
    syms = a.symbols or NIFTY_200_SAMPLE
    daily = load_yfinance(syms, period="6mo", interval="1d")
    meta = load_meta(a.meta)
    today = pd.Timestamp.now(tz="Asia/Kolkata").tz_localize(None).normalize()
    cands = []
    for s, d in daily.items():
        hist = d[d.index.normalize() < today]
        live_px = d["open"].iloc[-1] if d.index[-1].normalize() == today else hist["close"].iloc[-1]
        m = meta.get(s, StockMeta())
        m.has_news = s in (a.news or [])
        cands.append(build_candidate(s, hist, live_px, m, cfg))
    sectors = sector_trends_from_gaps(cands, cfg)
    wl, rejects = build_watchlist(cands, bias, sectors, cfg, return_rejects=True)
    print(f"Market bias: {bias} (GIFT Nifty {a.gift:+.2f}%)   scanned {len(cands)}, "
          f"{len(cands) - len(rejects)} passed filters\n")
    rows = []
    for c in wl:
        lv = c.levels
        rows.append({"symbol": c.symbol, "score": c.score, "why": ", ".join(c.reasons), "price": round(c.price, 2),
                     "gap%": round(c.gap_pct, 2), "ATR%": round(c.atr_pct, 2),
                     **{k: round(lv[k], 2) for k in ("PDH", "PDL", "PDC", "pivot", "r1", "s1", "support", "resistance")}})
    df = pd.DataFrame(rows)
    print(df.to_string(index=False) if not df.empty else "No stocks passed.")
    if not df.empty:
        df.to_csv("watchlist_today.csv", index=False)
        print("\nSaved watchlist_today.csv. Remember: skip names with results/RBI events pending.")


def live(a, cfg):
    bias = market_bias(a.gift, cfg)
    syms = a.symbols or list(pd.read_csv("watchlist_today.csv")["symbol"])
    bars = load_yfinance(syms, period="30d", interval="5m")
    now = pd.Timestamp.now(tz="Asia/Kolkata").tz_localize(None)
    for s, df in bars.items():
        df = df[df.index + timedelta(minutes=cfg.bar_minutes) <= now]          # closed bars only
        day = df.index.normalize()
        today = df[day == day.max()]
        orng = opening_range(today, cfg)
        if orng is None or len(today) < 3:
            print(f"{s}: opening range not complete yet"); continue
        past_or = [g.iloc[:3]["volume"].sum() for _, g in df[day < day.max()].groupby(day[day < day.max()])]
        orng.rvol = orng.volume / np.mean(past_or[-cfg.rvol_lookback_days:]) if past_or else np.nan
        x = df.copy()
        x["vwap"], x["ema_f"], x["ema_s"], x["atr5"] = (session_vwap(x), ema(x["close"], cfg.ema_fast),
                                                         ema(x["close"], cfg.ema_slow), atr(x, cfg.atr_period))
        avg5 = x[x.index.normalize() < day.max()]["volume"].tail(75 * cfg.avg_5m_vol_lookback_days).mean()
        r = x.iloc[-1]
        bc = BarContext(r["close"], r["high"], r["low"], r["volume"], r["vwap"], r["ema_f"], r["ema_s"], avg5, r["atr5"])
        line = (f"{s}: ORH {orng.high:.2f} ORL {orng.low:.2f} RVOL {orng.rvol:.2f} | last {r['close']:.2f} "
                f"VWAP {r['vwap']:.2f} EMA9/21 {r['ema_f']:.2f}/{r['ema_s']:.2f} vol x{r['volume'] / avg5:.1f}")
        if orng.rvol < cfg.min_rvol:
            print(line + "  -> DROP (RVOL < %.1f)" % cfg.min_rvol); continue
        sig = entry_signal(bc, orng, bias, cfg) if cfg.entry_start <= x.index[-1].time() < cfg.entry_end else None
        if not sig:
            print(line + "  -> no signal"); continue
        prev_close = x[x.index.normalize() < day.max()]["close"].iloc[-1]
        why = skip_reason(sig, bc, orng, prev_close, cfg.circuit_band_pct, False, cfg)
        if why:
            print(line + f"  -> {sig} but SKIP ({why})"); continue
        stop = choose_stop(sig, r["close"], orng.high, orng.low, r["high"], r["low"], cfg)
        if stop is None:
            print(line + f"  -> {sig} but SKIP (no sensible stop)"); continue
        qty = position_size(cfg.capital, r["close"], stop, cfg)
        tg = targets(sig, r["close"], stop, cfg)
        print(line + f"\n   >>> {sig} ~{r['close']:.2f}  stop {stop:.2f}  qty {qty}  T1 {tg.t1:.2f}  T2 {tg.t2:.2f}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=["premarket", "live"])
    ap.add_argument("--gift", type=float, default=0.0)
    ap.add_argument("--symbols", nargs="*")
    ap.add_argument("--news", nargs="*")
    ap.add_argument("--meta")
    ap.add_argument("--capital", type=float, default=100_000)
    a = ap.parse_args()
    cfg = Config(capital=a.capital)
    premarket(a, cfg) if a.phase == "premarket" else live(a, cfg)
