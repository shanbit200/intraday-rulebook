"""Phase 1 (8:30 - 9:15): market bias, universe filters, scoring, watchlist, key levels."""
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional

import numpy as np
import pandas as pd

from .config import Config
from .indicators import atr, floor_pivots, swing_levels

BULLISH, BEARISH, NEUTRAL = "BULLISH", "BEARISH", "NEUTRAL"


# ---------------- Step 1 ----------------
def market_bias(gift_nifty_change_pct: float, cfg: Config = Config()) -> str:
    """BULLISH above +0.5%, BEARISH below -0.5%, else NEUTRAL.

    Pass GIFT Nifty's % change vs Nifty's previous close. In a backtest, where
    historical GIFT Nifty is rarely available, the Nifty 50 opening gap is used
    as a proxy. VIX / FII-DII are not scored by the method, so they are left
    to the trader's discretion (you can pass a pre-adjusted number here)."""
    if gift_nifty_change_pct is None or np.isnan(gift_nifty_change_pct):
        return NEUTRAL
    if gift_nifty_change_pct > cfg.bias_bull_pct:
        return BULLISH
    if gift_nifty_change_pct < cfg.bias_bear_pct:
        return BEARISH
    return NEUTRAL


def trend_label(change_pct: float, cfg: Config = Config()) -> str:
    """Same thresholds as market_bias; used to label a sector's direction."""
    return market_bias(change_pct, cfg)


# ---------------- data carried per stock ----------------
@dataclass
class StockMeta:
    """Things that come from outside price data (NSE lists, news feeds)."""
    sector: str = "UNKNOWN"
    in_ban_list: bool = False
    in_asm_gsm: bool = False
    circuit_band_pct: float = 20.0
    has_news: bool = False
    event_pending: bool = False   # results in market hours, RBI policy, ...


@dataclass
class Candidate:
    symbol: str
    price: float                 # pre-open / indicative open price
    prev_close: float
    prev_high: float
    prev_low: float
    avg_vol_20d: float
    avg_turnover_20d: float
    atr14: float
    meta: StockMeta = field(default_factory=StockMeta)
    score: int = 0
    reasons: List[str] = field(default_factory=list)
    levels: Dict[str, float] = field(default_factory=dict)

    @property
    def gap_pct(self) -> float:
        return (self.price - self.prev_close) / self.prev_close * 100

    @property
    def atr_pct(self) -> float:
        return self.atr14 / self.price * 100


def build_candidate(symbol: str, daily: pd.DataFrame, preopen_price: float,
                    meta: Optional[StockMeta] = None, cfg: Config = Config()) -> Optional[Candidate]:
    """`daily` = daily OHLCV up to and including the PREVIOUS session (no look-ahead)."""
    if daily is None or len(daily) < max(20, cfg.atr_period) + 1:
        return None
    last = daily.iloc[-1]
    tail = daily.tail(20)
    a = atr(daily, cfg.atr_period).iloc[-1]
    c = Candidate(
        symbol=symbol,
        price=float(preopen_price),
        prev_close=float(last["close"]),
        prev_high=float(last["high"]),
        prev_low=float(last["low"]),
        avg_vol_20d=float(tail["volume"].mean()),
        avg_turnover_20d=float((tail["close"] * tail["volume"]).mean()),
        atr14=float(a),
        meta=meta or StockMeta(),
    )
    c.levels = key_levels(daily, c.price)
    return c


# ---------------- Steps 2-4 ----------------
def passes_filters(c: Candidate, cfg: Config = Config()) -> (bool, str):
    m = c.meta
    if m.in_ban_list:
        return False, "F&O ban"
    if m.in_asm_gsm:
        return False, "ASM/GSM"
    if m.circuit_band_pct <= cfg.min_circuit_band_pct:
        return False, f"{m.circuit_band_pct:g}% circuit band"
    if c.avg_vol_20d < cfg.min_avg_volume_20d:
        return False, "low volume"
    if c.avg_turnover_20d < cfg.min_avg_turnover_20d:
        return False, "low turnover"
    if not (cfg.min_price <= c.price <= cfg.max_price):
        return False, "price out of range"
    if not (cfg.min_atr_pct <= c.atr_pct <= cfg.max_atr_pct):
        return False, f"ATR% {c.atr_pct:.2f} out of range"
    return True, ""


# ---------------- Steps 5-6 ----------------
def score_candidate(c: Candidate, bias: str, sector_trend: Dict[str, str], cfg: Config = Config()) -> int:
    s, why = 0, []
    if abs(c.gap_pct) > cfg.gap_threshold_pct:
        s += cfg.score_gap; why.append(f"gap {c.gap_pct:+.2f}%")
    if c.meta.has_news:
        s += cfg.score_news; why.append("news")
    st = sector_trend.get(c.meta.sector)
    if st is not None and st == bias and bias != NEUTRAL:
        s += cfg.score_sector; why.append(f"sector {st}")
    near = cfg.near_pd_level_pct / 100
    if abs(c.price - c.prev_high) / c.prev_high <= near or abs(c.price - c.prev_low) / c.prev_low <= near:
        s += cfg.score_near_pd_level; why.append("near PDH/PDL")
    if cfg.atr_sweet_min <= c.atr_pct <= cfg.atr_sweet_max:
        s += cfg.score_atr_sweet; why.append(f"ATR% {c.atr_pct:.2f}")
    c.score, c.reasons = s, why
    return s


def build_watchlist(candidates: Iterable[Candidate], bias: str, sector_trend: Dict[str, str],
                    cfg: Config = Config(), return_rejects: bool = False):
    """Filter, score and return the top `cfg.watchlist_size` candidates.
    Ties are broken by |gap%| (larger first), then by turnover."""
    kept, rejects = [], {}
    for c in candidates:
        if c is None:
            continue
        ok, why = passes_filters(c, cfg)
        if not ok:
            rejects[c.symbol] = why
            continue
        score_candidate(c, bias, sector_trend, cfg)
        if c.score >= cfg.min_score:
            kept.append(c)
    kept.sort(key=lambda c: (c.score, abs(c.gap_pct), c.avg_turnover_20d), reverse=True)
    wl = kept[: cfg.watchlist_size]
    return (wl, rejects) if return_rejects else wl


# ---------------- Step 7 ----------------
def key_levels(daily: pd.DataFrame, price: float) -> Dict[str, float]:
    last = daily.iloc[-1]
    lv = {"PDH": float(last["high"]), "PDL": float(last["low"]), "PDC": float(last["close"])}
    lv.update(floor_pivots(lv["PDH"], lv["PDL"], lv["PDC"]))
    lv.update(swing_levels(daily, price))
    return lv


def sector_trends_from_gaps(candidates: Iterable[Candidate], cfg: Config = Config()) -> Dict[str, str]:
    """Label each sector by the average opening gap of its stocks (backtest proxy
    for 'sector trends with market bias'). Live, you may prefer sector index futures."""
    by_sector: Dict[str, list] = {}
    for c in candidates:
        if c is not None:
            by_sector.setdefault(c.meta.sector, []).append(c.gap_pct)
    return {s: trend_label(float(np.mean(g)), cfg) for s, g in by_sector.items()}
