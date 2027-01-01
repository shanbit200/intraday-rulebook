"""Breakout of the previous day's high or low."""
from ..premarket import BEARISH, BULLISH
from .base import Signal, Strategy, swing_stops


class PrevDayBreakout(Strategy):
    name = "prev_day_breakout"
    description = "First close beyond yesterday's high or low, on strong volume"

    def signal(self, s, cfg):
        if len(s.today) < 2:
            return None
        b, last_close = s.bar, s.today["close"].iloc[-2]
        pdh, pdl = s.cand.prev_high, s.cand.prev_low
        if not (b.avg_5m_vol > 0 and b.volume >= cfg.breakout_vol_mult * b.avg_5m_vol):
            return None
        if s.bias != BEARISH and last_close <= pdh < b.close and b.close > b.vwap and b.ema_fast > b.ema_slow:
            return Signal("BUY", swing_stops(s, "BUY", 1, cfg), level=pdh)
        if s.bias != BULLISH and last_close >= pdl > b.close and b.close < b.vwap and b.ema_fast < b.ema_slow:
            return Signal("SELL", swing_stops(s, "SELL", 1, cfg), level=pdl)
        return None
