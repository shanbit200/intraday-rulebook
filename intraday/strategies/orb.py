"""Opening-range breakout: the original method (Steps 8-12 in the README)."""
from ..signals import entry_signal
from .base import Signal, Strategy


class OpeningRangeBreakout(Strategy):
    name = "orb"
    description = "Breakout of the 9:15-9:30 range on strong volume"

    def signal(self, s, cfg):
        side = entry_signal(s.bar, s.orng, s.bias, cfg)
        if side == "BUY":
            return Signal("BUY", {"or": s.orng.low, "candle": s.bar.low}, level=s.orng.high)
        if side == "SELL":
            return Signal("SELL", {"or": s.orng.high, "candle": s.bar.high}, level=s.orng.low)
        return None
