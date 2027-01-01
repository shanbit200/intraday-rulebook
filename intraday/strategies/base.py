"""What every strategy provides. The engine (backtest.py) does everything else: stock
filters, watchlist, fills, position size, trade management, daily limits and costs."""
from dataclasses import dataclass
from typing import Dict, Optional

import numpy as np
import pandas as pd

from ..config import Config
from ..premarket import Candidate
from ..signals import BarContext, OpeningRange


@dataclass
class Snapshot:
    """What is known when a 5-minute candle closes."""
    bar: BarContext              # the candle that just closed, with its indicators
    today: pd.DataFrame          # today's candles up to and including it (also vwap, ema_f, ema_s, atr5)
    orng: OpeningRange           # 9:15-9:30 high, low, RVOL
    bias: str                    # BULLISH, BEARISH or NEUTRAL
    cand: Candidate              # previous day's high/low/close, score, key levels


@dataclass
class Signal:
    """Enter at the next candle's open."""
    side: str                        # "BUY" or "SELL"
    stops: Dict[str, float]          # possible stop prices; risk.pick_stop chooses one
    level: Optional[float] = None    # breakout level, for the "too extended" rule (None = rule not used)
    target: Optional[float] = None   # where we expect price to go; skipped if it isn't worth the risk


class Strategy:
    name = ""
    description = ""
    settings: dict = {}              # Config fields this strategy changes from the defaults

    def signal(self, s: Snapshot, cfg: Config) -> Optional[Signal]:
        raise NotImplementedError


def swing_stops(s: Snapshot, side: str, bars: int, cfg: Config) -> Dict[str, float]:
    """Stop beyond the low (high for shorts) of the last `bars` candles, plus a slightly
    wider one that is used when the first is too close to be sensible."""
    last = s.today.tail(bars)
    price = float(last["low"].min() if side == "BUY" else last["high"].max())
    stops = {"swing": price}
    if not np.isnan(s.bar.atr_ext):
        pad = cfg.stop_buffer_atr * s.bar.atr_ext
        stops["swing_buffer"] = price - pad if side == "BUY" else price + pad
    return stops
