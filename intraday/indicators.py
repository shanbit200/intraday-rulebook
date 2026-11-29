"""Indicator helpers: ATR, EMA, session VWAP, pivots."""
import numpy as np
import pandas as pd


def true_range(df: pd.DataFrame) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr = pd.concat(
        [df["high"] - df["low"], (df["high"] - prev_close).abs(), (df["low"] - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    return tr


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Wilder's ATR."""
    return true_range(df).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


def ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False).mean()


def session_vwap(bars: pd.DataFrame) -> pd.Series:
    """VWAP that resets every trading day. `bars` must have a DatetimeIndex."""
    typical = (bars["high"] + bars["low"] + bars["close"]) / 3
    pv = typical * bars["volume"]
    day = bars.index.normalize()
    cum_pv = pv.groupby(day).cumsum()
    cum_v = bars["volume"].groupby(day).cumsum()
    return cum_pv / cum_v.replace(0, np.nan)


def floor_pivots(high: float, low: float, close: float) -> dict:
    """Classic floor pivots from the previous day's H/L/C."""
    p = (high + low + close) / 3
    return {
        "pivot": p,
        "r1": 2 * p - low,
        "s1": 2 * p - high,
        "r2": p + (high - low),
        "s2": p - (high - low),
    }


def swing_levels(daily: pd.DataFrame, price: float, lookback: int = 20, window: int = 2) -> dict:
    """Nearest resistance above and support below `price`, from swing highs/lows
    of the last `lookback` daily bars (a swing high is higher than `window` bars on each side)."""
    d = daily.tail(lookback)
    highs, lows = d["high"].values, d["low"].values
    swing_h, swing_l = [], []
    for i in range(window, len(d) - window):
        if highs[i] == highs[i - window:i + window + 1].max():
            swing_h.append(highs[i])
        if lows[i] == lows[i - window:i + window + 1].min():
            swing_l.append(lows[i])
    above = [h for h in swing_h if h > price]
    below = [l for l in swing_l if l < price]
    return {
        "resistance": min(above) if above else (d["high"].max() if len(d) else np.nan),
        "support": max(below) if below else (d["low"].min() if len(d) else np.nan),
    }
