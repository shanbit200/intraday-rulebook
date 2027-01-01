"""Bet that a price stretched far from VWAP snaps back to it. Trades against the move."""
from datetime import time

import numpy as np

from ..premarket import NEUTRAL
from .base import Signal, Strategy, swing_stops


class VwapReversion(Strategy):
    name = "vwap_reversion"
    description = "Neutral market: price far from VWAP turns back; exit at VWAP"
    # target_vwap replaces T1/T2 and the VWAP exit. Heavy opening volume suggests a real
    # trend, so it isn't required here, and the first 45 minutes are left alone.
    settings = {"target_vwap": True, "min_rvol": 0.0, "entry_start": time(10, 0)}

    def signal(self, s, cfg):
        b = s.bar
        if s.bias != NEUTRAL or len(s.today) < 2 or np.isnan(b.atr_ext):
            return None
        open_, prev = s.today["open"].iloc[-1], s.today.iloc[-2]
        stretch = cfg.stretch_atr * b.atr_ext
        if b.vwap - b.close >= stretch and b.close > open_ and b.close > prev["high"]:
            side = "BUY"
        elif b.close - b.vwap >= stretch and b.close < open_ and b.close < prev["low"]:
            side = "SELL"
        else:
            return None
        return Signal(side, swing_stops(s, side, cfg.swing_stop_bars, cfg), target=b.vwap)
