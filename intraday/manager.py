"""Phase 5: managing open trades, and Step 17 daily limits."""
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional

from .config import Config
from .risk import apply_slippage, trade_costs


@dataclass
class Fill:
    time: datetime
    qty: int
    price: float
    reason: str


@dataclass
class Trade:
    symbol: str
    side: str                    # "BUY" (long) or "SELL" (short)
    entry_time: datetime
    entry: float
    stop: float
    qty: int
    t1: float
    t2: float
    setup: str = "ORB"
    score: int = 0
    initial_stop: float = 0.0
    remaining: int = 0
    t1_hit: bool = False
    fills: List[Fill] = field(default_factory=list)
    rules_followed: bool = True
    notes: str = ""
    target_vwap: bool = False    # exit at VWAP instead of T1/T2 (t1 = t2 = VWAP at the signal)

    def __post_init__(self):
        self.initial_stop = self.initial_stop or self.stop
        self.remaining = self.remaining or self.qty

    @property
    def is_long(self) -> bool:
        return self.side == "BUY"

    @property
    def is_open(self) -> bool:
        return self.remaining > 0

    @property
    def risk_per_share(self) -> float:
        return abs(self.entry - self.initial_stop)

    # ---------- P&L ----------
    def gross_pnl(self) -> float:
        d = 1 if self.is_long else -1
        return sum(d * (f.price - self.entry) * f.qty for f in self.fills)

    def costs(self, cfg: Config) -> float:
        entry_val = self.entry * self.qty
        exit_vals = [f.price * f.qty for f in self.fills]
        return trade_costs([entry_val], exit_vals, cfg) if self.is_long else trade_costs(exit_vals, [entry_val], cfg)

    def net_pnl(self, cfg: Config) -> float:
        return self.gross_pnl() - self.costs(cfg)

    def r_multiple(self, cfg: Config) -> float:
        risk = self.risk_per_share * self.qty
        return self.net_pnl(cfg) / risk if risk else 0.0

    def avg_exit(self) -> float:
        q = sum(f.qty for f in self.fills)
        return sum(f.price * f.qty for f in self.fills) / q if q else float("nan")

    def exit_time(self):
        return self.fills[-1].time if self.fills else None

    def exit_reason(self) -> str:
        return "+".join(f.reason for f in self.fills)

    # ---------- management ----------
    def _exit(self, t, qty, price, reason, cfg, market=True):
        qty = min(qty, self.remaining)
        if qty <= 0:
            return
        if market:  # market orders pay slippage; resting limit targets don't
            price = apply_slippage(price, is_buy=not self.is_long, cfg=cfg)
        self.fills.append(Fill(t, qty, price, reason))
        self.remaining -= qty

    def on_bar(self, t: datetime, o: float, h: float, l: float, c: float,
               vwap: float, ema_fast: float, cfg: Config = Config()) -> None:
        """Process one 5-minute bar (Steps 14-16). Within a bar the order is:
        square-off time, stop, T1, T2, then close-based rules (VWAP, trailing).
        When a stop and a target fall inside the same bar we assume the stop
        came first, which is the conservative choice."""
        if not self.is_open:
            return
        long = self.is_long

        # Step 16c: 3:10 PM square-off
        if t.time() >= cfg.square_off:
            self._exit(t, self.remaining, o, "time", cfg)
            return

        # Step 16a: stop-loss (fill at the stop, or at the open if it gapped through)
        if (long and l <= self.stop) or (not long and h >= self.stop):
            px = min(o, self.stop) if long else max(o, self.stop)
            reason = "trail" if self.t1_hit and self.stop != self.entry else ("breakeven" if self.t1_hit else "stop")
            self._exit(t, self.remaining, px, reason, cfg)
            return

        # VWAP is the target: no T1/T2, trailing or wrong-side-of-VWAP exit
        if self.target_vwap:
            if (long and c >= vwap) or (not long and c <= vwap):
                self._exit(t, self.remaining, c, "vwap_target", cfg)
            return

        # Step 14: T1 -> book half, stop to entry
        if not self.t1_hit and ((long and h >= self.t1) or (not long and l <= self.t1)):
            book = max(1, int(round(self.qty * cfg.t1_book_fraction))) if self.qty > 1 else self.qty
            self._exit(t, book, self.t1, "T1", cfg, market=False)
            self.t1_hit = True
            if cfg.move_stop_to_entry_after_t1:
                self.stop = self.entry
        # Step 14: T2
        if self.is_open and self.t1_hit and ((long and h >= self.t2) or (not long and l <= self.t2)):
            self._exit(t, self.remaining, self.t2, "T2", cfg, market=False)
            return
        if not self.is_open:
            return

        # Step 16b: candle closes on the wrong side of VWAP
        if cfg.exit_on_vwap_close and ((long and c < vwap) or (not long and c > vwap)):
            self._exit(t, self.remaining, c, "vwap", cfg)
            return

        # Step 15: trail with the 9 EMA after T1 (never loosen the stop)
        if self.t1_hit and cfg.trail_with_ema_after_t1:
            self.stop = max(self.stop, ema_fast) if long else min(self.stop, ema_fast)

    def force_close(self, t, price, reason, cfg: Config = Config()):
        self._exit(t, self.remaining, price, reason, cfg)


class DailyLimits:
    """Step 17: stop for the day after max loss or N losers; cap trades per day."""

    def __init__(self, cfg: Config, capital: float):
        self.cfg, self.capital = cfg, capital
        self.trades_taken = 0
        self.losers = 0
        self.realized = 0.0
        self.symbols_traded = set()

    def record_closed(self, net_pnl: float):
        self.realized += net_pnl
        if net_pnl < 0:
            self.losers += 1

    def can_trade(self, symbol: str, open_risk: float = 0.0, new_risk: float = 0.0) -> (bool, str):
        """`open_risk`: what the open trades lose if stopped out. `new_risk`: the same for
        the trade being considered, once its size is known."""
        c = self.cfg
        if self.trades_taken >= c.max_trades_per_day:
            return False, "max trades for the day"
        if self.losers >= c.max_losing_trades:
            return False, "max losing trades"
        # count risk on open trades so we can't blow through the daily loss cap
        if -(self.realized - open_risk) >= self.capital * c.max_daily_loss_pct / 100:
            return False, "daily loss limit"
        if open_risk + new_risk - self.realized > self.capital * c.max_daily_loss_pct / 100:
            return False, "could exceed daily loss limit"
        if c.one_trade_per_stock_per_day and symbol in self.symbols_traded:
            return False, "already traded this stock today"
        return True, ""

    def record_entry(self, symbol: str):
        self.trades_taken += 1
        self.symbols_traded.add(symbol)

    @property
    def halted(self) -> bool:
        c = self.cfg
        return (self.losers >= c.max_losing_trades
                or -self.realized >= self.capital * c.max_daily_loss_pct / 100)
