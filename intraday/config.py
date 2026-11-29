"""All tunable thresholds in one place.

Every number in the method (1%, 1.5x, Rs 50 crore, ...) is a starting point,
not a proven value. Change them here (or pass a modified Config) and re-run the
backtest to see how each one matters.
"""
from dataclasses import dataclass, field, replace
from datetime import time


@dataclass
class Config:
    # ---- Step 1: market bias (GIFT Nifty / index gap, in %) ----
    bias_bull_pct: float = 0.5
    bias_bear_pct: float = -0.5

    # ---- Step 3: liquidity filter ----
    min_avg_volume_20d: float = 1_000_000        # 10 lakh shares
    min_avg_turnover_20d: float = 50e7           # Rs 50 crore
    min_price: float = 100.0
    max_price: float = 5000.0

    # ---- Step 4: volatility filter (ATR(14)/price, in %) ----
    atr_period: int = 14
    min_atr_pct: float = 1.5
    max_atr_pct: float = 4.0

    # ---- Step 5/6: catalyst and scoring ----
    gap_threshold_pct: float = 1.0
    score_gap: int = 2
    score_news: int = 2
    score_sector: int = 1
    score_near_pd_level: int = 1
    near_pd_level_pct: float = 0.5               # "near" PDH/PDL = within 0.5%
    score_atr_sweet: int = 1
    atr_sweet_min: float = 2.0
    atr_sweet_max: float = 3.0
    watchlist_size: int = 5
    min_score: int = 0                           # require at least this score to be on the watchlist

    # ---- Step 2: exclusions ----
    min_circuit_band_pct: float = 5.0            # skip stocks whose band is <= this (2%/5% bands)

    # ---- Step 8: opening range & RVOL ----
    market_open: time = time(9, 15)
    or_minutes: int = 15
    rvol_lookback_days: int = 20
    min_rvol: float = 1.5

    # ---- Steps 9/10: entries ----
    bar_minutes: int = 5
    entry_start: time = time(9, 30)
    entry_end: time = time(13, 30)
    ema_fast: int = 9
    ema_slow: int = 21
    breakout_vol_mult: float = 1.5
    avg_5m_vol_lookback_days: int = 20
    fill_on_next_open: bool = True               # True: fill at next bar's open (realistic). False: at signal close.

    # ---- Step 11: skip rules ----
    max_extension_atr: float = 1.5               # skip if close is > 1.5 x ATR beyond breakout level
    extension_atr_source: str = "5m"             # "5m" = ATR(14) on 5-min bars, "daily" = daily ATR(14)
    circuit_band_pct: float = 20.0               # assumed band when none is supplied
    circuit_buffer_pct: float = 1.0              # skip if within 1% of the circuit limit

    # ---- Step 12: stop-loss ----
    stop_mode: str = "tighter"                   # "tighter", "or" (ORL/ORH) or "candle" (breakout candle)
    min_risk_pct: float = 0.25                   # "sensible": a stop closer than 0.25% of price is noise
    max_risk_pct: float = 2.5                    # ... and wider than 2.5% is too wide; skip

    # ---- Step 13: position sizing ----
    capital: float = 100_000.0
    risk_per_trade_pct: float = 1.0
    leverage: float = 5.0                        # intraday MIS margin multiplier

    # ---- Step 14: targets ----
    t1_r: float = 1.5
    t1_book_fraction: float = 0.5
    t2_r: float = 2.5
    move_stop_to_entry_after_t1: bool = True

    # ---- Steps 15/16: management and exits ----
    trail_with_ema_after_t1: bool = True
    exit_on_vwap_close: bool = True
    square_off: time = time(15, 10)

    # ---- Step 17: daily limits ----
    max_daily_loss_pct: float = 2.5
    max_losing_trades: int = 3
    max_trades_per_day: int = 3
    one_trade_per_stock_per_day: bool = True

    # ---- costs (approximate Indian intraday equity charges) ----
    include_costs: bool = True
    brokerage_per_order: float = 20.0            # flat, or 0.03% if lower
    brokerage_pct: float = 0.03
    stt_sell_pct: float = 0.025
    exchange_pct: float = 0.00297
    sebi_pct: float = 0.0001
    stamp_buy_pct: float = 0.003
    gst_pct: float = 18.0
    slippage_pct: float = 0.02                   # per side, applied to the fill price

    def with_(self, **kw) -> "Config":
        """Return a copy with some fields changed: cfg.with_(min_rvol=2.0)."""
        return replace(self, **kw)
