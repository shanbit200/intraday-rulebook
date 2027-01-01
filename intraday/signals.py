"""Phases 2-3: opening range, RVOL, entry signals and skip rules."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

import numpy as np
import pandas as pd

from .config import Config
from .premarket import BEARISH, BULLISH


@dataclass
class OpeningRange:
    high: float
    low: float
    volume: float
    rvol: float


def opening_range(day_bars: pd.DataFrame, cfg: Config = Config()) -> Optional[OpeningRange]:
    """ORH/ORL/volume of the first `or_minutes` of the session (Step 8)."""
    if day_bars.empty:
        return None
    start = day_bars.index[0].normalize() + timedelta(hours=cfg.market_open.hour, minutes=cfg.market_open.minute)
    end = start + timedelta(minutes=cfg.or_minutes)
    orb = day_bars[(day_bars.index >= start) & (day_bars.index < end)]
    if len(orb) < max(1, cfg.or_minutes // cfg.bar_minutes):   # range not complete yet
        return None
    return OpeningRange(float(orb["high"].max()), float(orb["low"].min()), float(orb["volume"].sum()), np.nan)


def relative_volume(current_volume: float, past_same_time_volumes) -> float:
    """RVOL = volume so far / average volume for the same time of day on past days."""
    past = [v for v in past_same_time_volumes if v and not np.isnan(v)]
    if not past:
        return np.nan
    avg = float(np.mean(past))
    return current_volume / avg if avg > 0 else np.nan


@dataclass
class BarContext:
    """Everything the entry rule looks at on one closed 5-minute candle."""
    close: float
    high: float
    low: float
    volume: float
    vwap: float
    ema_fast: float
    ema_slow: float
    avg_5m_vol: float
    atr_ext: float          # ATR used for the "too late" check


def entry_signal(bar: BarContext, orng: OpeningRange, bias: str, cfg: Config = Config()) -> Optional[str]:
    """Steps 9 and 10. Returns "BUY", "SELL" or None."""
    vol_ok = bar.avg_5m_vol > 0 and bar.volume >= cfg.breakout_vol_mult * bar.avg_5m_vol
    long_ok = (bias != BEARISH and bar.close > orng.high and bar.close > bar.vwap
               and bar.ema_fast > bar.ema_slow and vol_ok)
    short_ok = (bias != BULLISH and bar.close < orng.low and bar.close < bar.vwap
                and bar.ema_fast < bar.ema_slow and vol_ok)
    return "BUY" if long_ok else "SELL" if short_ok else None


def skip_reason(side: str, bar: BarContext, orng: OpeningRange, prev_close: float,
                circuit_band_pct: float, event_pending: bool, cfg: Config = Config(),
                level: Optional[float] = None, check_extension: bool = True) -> Optional[str]:
    """Step 11. Returns a reason string if the trade should be skipped.
    `level` is the breakout level; by default the opening-range high or low."""
    if level is None:
        level = orng.high if side == "BUY" else orng.low
    if check_extension and bar.atr_ext and not np.isnan(bar.atr_ext):
        if abs(bar.close - level) > cfg.max_extension_atr * bar.atr_ext:
            return "too extended from breakout"
    band = (circuit_band_pct or cfg.circuit_band_pct) / 100
    upper, lower = prev_close * (1 + band), prev_close * (1 - band)
    buf = cfg.circuit_buffer_pct / 100
    if side == "BUY" and bar.close >= upper * (1 - buf):
        return "near upper circuit"
    if side == "SELL" and bar.close <= lower * (1 + buf):
        return "near lower circuit"
    if event_pending:
        return "event pending"
    return None
