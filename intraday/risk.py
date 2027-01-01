"""Phase 4: stop-loss, position size, targets, and trading costs."""
import math
from dataclasses import dataclass
from typing import Dict, Optional

from .config import Config


def choose_stop(side: str, entry: float, orh: float, orl: float,
                candle_high: float, candle_low: float, cfg: Config = Config()) -> Optional[float]:
    """Step 12. Long: ORL or breakout-candle low; short: ORH or breakout-candle high.

    "tighter" picks the stop closest to entry whose risk is still at least
    `min_risk_pct` of price; if neither fits, uses the wider one. Returns None
    when even the chosen stop is wider than `max_risk_pct` (skip the trade)."""
    opts = {"or": orl, "candle": candle_low} if side == "BUY" else {"or": orh, "candle": candle_high}
    return pick_stop(side, entry, opts, cfg)


def pick_stop(side: str, entry: float, opts: Dict[str, float], cfg: Config = Config()) -> Optional[float]:
    """Choose among named stop prices, as described in choose_stop."""
    valid = {k: v for k, v in opts.items() if (v < entry if side == "BUY" else v > entry)}
    if not valid:
        return None
    if cfg.stop_mode in valid:
        stop = valid[cfg.stop_mode]
    else:
        ranked = sorted(valid.values(), key=lambda s: abs(entry - s))   # tightest first
        min_risk = entry * cfg.min_risk_pct / 100
        sensible = [s for s in ranked if abs(entry - s) >= min_risk]
        stop = sensible[0] if sensible else ranked[-1]
    if abs(entry - stop) / entry * 100 > cfg.max_risk_pct:
        return None
    return float(stop)


def position_size(capital: float, entry: float, stop: float, cfg: Config = Config(),
                  margin_in_use: float = 0.0) -> int:
    """Step 13. qty = floor(capital x risk% / |entry - stop|), capped so that
    qty x entry <= (capital x leverage) - exposure already open."""
    rps = abs(entry - stop)
    if rps <= 0:
        return 0
    qty = math.floor(capital * cfg.risk_per_trade_pct / 100 / rps)
    buying_power = max(0.0, capital * cfg.leverage - margin_in_use)
    qty = min(qty, math.floor(buying_power / entry))
    return max(qty, 0)


@dataclass
class Targets:
    t1: float
    t2: float
    risk: float


def targets(side: str, entry: float, stop: float, cfg: Config = Config()) -> Targets:
    """Step 14. T1 = entry +/- 1.5R, T2 = entry +/- 2.5R."""
    r = abs(entry - stop)
    d = 1 if side == "BUY" else -1
    return Targets(entry + d * cfg.t1_r * r, entry + d * cfg.t2_r * r, r)


def apply_slippage(price: float, is_buy: bool, cfg: Config = Config()) -> float:
    s = cfg.slippage_pct / 100
    return price * (1 + s) if is_buy else price * (1 - s)


def trade_costs(buy_orders, sell_orders, cfg: Config = Config()) -> float:
    """Approximate Indian intraday equity charges. `buy_orders` / `sell_orders`
    are lists of order values in Rs (a partial exit is a separate order)."""
    if not cfg.include_costs:
        return 0.0
    buy_value, sell_value = sum(buy_orders), sum(sell_orders)
    brok = sum(min(cfg.brokerage_per_order, v * cfg.brokerage_pct / 100) for v in list(buy_orders) + list(sell_orders))
    stt = sell_value * cfg.stt_sell_pct / 100
    exch = (buy_value + sell_value) * cfg.exchange_pct / 100
    sebi = (buy_value + sell_value) * cfg.sebi_pct / 100
    stamp = buy_value * cfg.stamp_buy_pct / 100
    gst = (brok + exch + sebi) * cfg.gst_pct / 100
    return brok + stt + exch + sebi + stamp + gst
