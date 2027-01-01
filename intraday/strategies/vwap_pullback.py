"""Join a trend after it dips to VWAP and turns back."""
from ..premarket import BEARISH, BULLISH
from .base import Signal, Strategy, swing_stops


class VwapPullback(Strategy):
    name = "vwap_pullback"
    description = "A trending stock dips to VWAP, then closes back in the trend's direction"

    def signal(self, s, cfg):
        n = cfg.pullback_trend_bars
        if len(s.today) < n + 1:
            return None
        b, before = s.bar, s.today.iloc[-n - 1:-1]
        open_, touch = s.today["open"].iloc[-1], b.vwap * cfg.pullback_touch_pct / 100
        if (s.bias != BEARISH and (before["close"] > before["vwap"]).all() and b.ema_fast > b.ema_slow
                and b.low <= b.vwap + touch and b.close > b.vwap and b.close > open_):
            side = "BUY"
        elif (s.bias != BULLISH and (before["close"] < before["vwap"]).all() and b.ema_fast < b.ema_slow
                and b.high >= b.vwap - touch and b.close < b.vwap and b.close < open_):
            side = "SELL"
        else:
            return None
        return Signal(side, swing_stops(s, side, cfg.swing_stop_bars, cfg), level=b.vwap)
