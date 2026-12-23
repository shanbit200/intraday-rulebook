"""Data loading: your own CSVs, Yahoo Finance (free, last ~60 days of 5-min bars),
and a synthetic generator for testing the code without any data.

All intraday frames use a tz-naive DatetimeIndex in IST (bar START time) and
lower-case columns: open, high, low, close, volume.
"""
import glob
import os
from datetime import date, datetime, time, timedelta
from typing import Dict, Iterable, Optional, Set, Tuple

import numpy as np
import pandas as pd

from .premarket import StockMeta

OHLCV = ["open", "high", "low", "close", "volume"]


def _clean(df: pd.DataFrame) -> pd.DataFrame:
    df = df.rename(columns=str.lower)
    df = df[[c for c in OHLCV if c in df.columns]].astype(float)
    df = df[~df.index.duplicated(keep="last")].sort_index()
    return df.dropna(subset=["open", "high", "low", "close"])


def session_only(df: pd.DataFrame, start=time(9, 15), end=time(15, 30)) -> pd.DataFrame:
    t = df.index.time
    return df[(t >= start) & (t < end)]


# ---------------- CSV ----------------
def load_csv(path: str) -> Dict[str, pd.DataFrame]:
    """Load 5-minute bars from CSV.

    Accepts either one long file with columns
        symbol, datetime, open, high, low, close, volume
    or a folder of files named <SYMBOL>.csv with columns
        datetime, open, high, low, close, volume
    (broker exports from Kite/Upstox/Dhan historical APIs fit easily).
    """
    out = {}
    files = sorted(glob.glob(os.path.join(path, "*.csv"))) if os.path.isdir(path) else [path]
    for f in files:
        df = pd.read_csv(f)
        df.columns = [c.lower().strip() for c in df.columns]
        tcol = next(c for c in ("datetime", "date", "timestamp", "time") if c in df.columns)
        df[tcol] = pd.to_datetime(df[tcol])
        if getattr(df[tcol].dt, "tz", None) is not None:
            df[tcol] = df[tcol].dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
        if "symbol" in df.columns:
            for sym, g in df.groupby("symbol"):
                out[str(sym)] = session_only(_clean(g.set_index(tcol)))
        else:
            sym = os.path.splitext(os.path.basename(f))[0]
            out[sym] = session_only(_clean(df.set_index(tcol)))
    return out


def save_csv(bars: Dict[str, pd.DataFrame], path: str) -> None:
    frames = []
    for sym, df in bars.items():
        d = df.copy()
        d.insert(0, "symbol", sym)
        frames.append(d.rename_axis("datetime").reset_index())
    pd.concat(frames).to_csv(path, index=False)


def _flag(v, column: str) -> bool:
    """Yes/no cell of a CSV. Blank means no; anything unclear is an error, not a guess."""
    if pd.isna(v):
        return False
    s = str(v).strip().lower()
    if s in ("true", "yes", "y", "1", "1.0"):
        return True
    if s in ("false", "no", "n", "0", "0.0", ""):
        return False
    raise ValueError(f"{column}: expected yes/no or True/False, got {v!r}")


def load_meta(path: Optional[str]) -> Dict[str, StockMeta]:
    """CSV: symbol, sector, in_ban_list, in_asm_gsm, circuit_band_pct (missing column or blank cell -> default)."""
    if not path or not os.path.exists(path):
        return {}
    df = pd.read_csv(path)
    out = {}
    for _, r in df.iterrows():
        out[str(r["symbol"])] = StockMeta(
            sector=str(r["sector"]) if pd.notna(r.get("sector")) else "UNKNOWN",
            in_ban_list=_flag(r.get("in_ban_list"), "in_ban_list"),
            in_asm_gsm=_flag(r.get("in_asm_gsm"), "in_asm_gsm"),
            circuit_band_pct=float(r["circuit_band_pct"]) if pd.notna(r.get("circuit_band_pct")) else 20.0,
        )
    return out


def load_date_flags(path: Optional[str]) -> Set[Tuple[date, str]]:
    """CSV with columns date, symbol -> set of (date, symbol). Use for news days and pending events."""
    if not path or not os.path.exists(path):
        return set()
    df = pd.read_csv(path, parse_dates=["date"])
    return {(d.date(), str(s)) for d, s in zip(df["date"], df["symbol"])}


def load_bias_series(path: Optional[str]) -> Dict[date, float]:
    """CSV with columns date, change_pct (e.g. GIFT Nifty % change at 9:00 AM)."""
    if not path or not os.path.exists(path):
        return {}
    df = pd.read_csv(path, parse_dates=["date"])
    return {d.date(): float(v) for d, v in zip(df["date"], df["change_pct"])}


# ---------------- daily bars ----------------
def to_daily(bars: pd.DataFrame) -> pd.DataFrame:
    g = bars.groupby(bars.index.normalize())
    return pd.DataFrame({"open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
                         "close": g["close"].last(), "volume": g["volume"].sum()})


# ---------------- Yahoo Finance ----------------
def load_yfinance(symbols: Iterable[str], period: str = "60d", interval: str = "5m",
                  suffix: str = ".NS") -> Dict[str, pd.DataFrame]:
    """Free NSE data via `pip install yfinance`. Yahoo only serves 5-minute bars for
    the last ~60 days, so for 6-12 months of history use your broker's historical
    API and load_csv(). Use interval="1d", period="1y" for daily bars."""
    import yfinance as yf
    out = {}
    for s in symbols:
        tk = s if s.endswith(suffix) or s.startswith("^") else s + suffix
        df = yf.download(tk, period=period, interval=interval, auto_adjust=False, progress=False)
        if df is None or df.empty:
            continue
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        idx = df.index
        if idx.tz is not None:
            idx = idx.tz_convert("Asia/Kolkata").tz_localize(None)
        df.index = idx
        df = _clean(df)
        out[s.replace(suffix, "")] = session_only(df) if interval.endswith("m") else df
    return out


# ---------------- synthetic data ----------------
SECTORS = ["BANK", "IT", "AUTO", "PHARMA", "METAL", "ENERGY", "FMCG", "INFRA"]


def synthetic_market(n_stocks: int = 40, n_days: int = 260, seed: int = 7,
                     start: str = "2025-01-01") -> Tuple[Dict[str, pd.DataFrame], pd.DataFrame, Dict[str, StockMeta]]:
    """Random but realistic-looking NSE-like 5-minute data for testing the pipeline.

    Returns (bars_by_symbol, nifty_bars, meta). It has no real edge built in,
    beyond some days trending in the direction of their gap, so use it to check
    the code, not to judge the strategy."""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range(start, periods=n_days)
    bar_times = [timedelta(hours=9, minutes=15) + timedelta(minutes=5 * i) for i in range(75)]
    u_shape = np.array([2.6 if i < 3 else 1.6 if i < 12 else 1.0 if i < 60 else 1.5 for i in range(75)])
    u_shape /= u_shape.mean()

    mkt_gap = rng.normal(0, 0.45, n_days)                    # % gap of the index
    mkt_drift = rng.normal(0, 0.55, n_days) + 0.25 * np.sign(mkt_gap) * rng.random(n_days)

    def make_series(p0, sigma_d, avg_vol, beta, gap_extra_prob, idio_scale=1.0):
        rows, price = [], p0
        for di, d in enumerate(days):
            gap = beta * mkt_gap[di] + rng.normal(0, 0.35 * sigma_d) * idio_scale
            news = rng.random() < gap_extra_prob
            if news:
                gap += rng.choice([-1, 1]) * rng.uniform(1.0, 3.5)
            trend_day = rng.random() < 0.3
            drift_pct = beta * mkt_drift[di] + (np.sign(gap) * rng.uniform(0.3, 1.2) * sigma_d / 2 if trend_day else 0.0)
            drift_pct += rng.normal(0, 0.3 * sigma_d) * idio_scale
            open_ = price * (1 + gap / 100)
            bar_sigma = sigma_d / 100 / np.sqrt(75) * (1.4 if news else 1.0)
            day_vol = avg_vol * rng.lognormal(0, 0.25) * (2.0 if news or abs(gap) > 1 else 1.0)
            px = open_
            for bi, bt in enumerate(bar_times):
                steps = px * np.cumprod(1 + rng.normal(drift_pct / 100 / 375, bar_sigma / np.sqrt(5), 5))
                o, c = px, steps[-1]
                h = max(o, steps.max()) * (1 + abs(rng.normal(0, bar_sigma / 4)))
                l = min(o, steps.min()) * (1 - abs(rng.normal(0, bar_sigma / 4)))
                v = day_vol / 75 * u_shape[bi] * rng.lognormal(0, 0.35) * (1 + 8 * abs(c - o) / o / max(bar_sigma, 1e-9) / 10)
                rows.append((d + bt, o, h, l, c, int(v)))
                px = c
            price = px
        return pd.DataFrame(rows, columns=["datetime"] + OHLCV).set_index("datetime")

    bars, meta = {}, {}
    for i in range(n_stocks):
        sym = f"STK{i + 1:02d}"
        p0 = float(rng.choice([rng.uniform(120, 600), rng.uniform(600, 2500), rng.uniform(2500, 6000)], p=[0.45, 0.45, 0.1]))
        sigma = rng.uniform(1.2, 3.8)
        avg_vol = rng.uniform(0.4e6, 8e6) * (500 / p0) ** 0.5
        bars[sym] = make_series(p0, sigma, avg_vol, beta=rng.uniform(0.6, 1.4), gap_extra_prob=0.05)
        meta[sym] = StockMeta(sector=SECTORS[i % len(SECTORS)],
                              in_asm_gsm=(i == n_stocks - 1),
                              circuit_band_pct=10.0 if i == n_stocks - 2 else 20.0)
    nifty = make_series(22000.0, 1.0, 1e6, beta=1.0, gap_extra_prob=0.0, idio_scale=0.0)
    return bars, nifty, meta
