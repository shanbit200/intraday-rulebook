"""Day-by-day, bar-by-bar backtest of the full method (Steps 1-18).

For each trading day it:
  1. sets market bias (your GIFT Nifty series if given, else the Nifty opening
     gap, else the average gap of the universe),
  2. builds candidates from daily data up to the previous close and the day's
     opening price (stand-in for the pre-open price), filters, scores and keeps
     the top N,
  3. records the 9:15-9:30 opening range and drops names with RVOL < 1.5,
  4. walks the 5-minute bars from 9:30, firing entries until 13:30, managing
     open trades and enforcing the daily limits, and squares off at 15:10,
  5. journals every trade.
No information from later bars is used to make a decision on an earlier bar.
"""
import copy
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Set, Tuple

import numpy as np
import pandas as pd

from .config import Config
from .data import to_daily
from .indicators import atr, ema, session_vwap
from .journal import Journal, breakdown, summary_stats, weekly_stats
from .manager import DailyLimits, Trade
from .premarket import (NEUTRAL, StockMeta, build_candidate, build_watchlist, market_bias,
                        sector_trends_from_gaps)
from .risk import Targets, apply_slippage, pick_stop, position_size, targets
from .signals import BarContext, OpeningRange, opening_range, skip_reason
from .strategies import Snapshot, get_strategy


@dataclass
class BacktestResult:
    trades: pd.DataFrame
    days: pd.DataFrame
    stats: dict
    weekly: pd.DataFrame
    by_exit: pd.DataFrame
    by_side: pd.DataFrame
    equity: pd.Series
    open_positions: List[Trade] = field(default_factory=list)   # live/paper mode only
    last_day: dict = field(default_factory=dict)                 # bias, watchlist, opening ranges of the last day
    closed_trades: List[Trade] = field(default_factory=list)    # Trade objects, same order as `trades`
    strategy: str = "orb"

    def report(self) -> str:
        s = self.stats
        lines = [f"=== Backtest summary: {self.strategy} ==="]
        for k, v in s.items():
            lines.append(f"{k:>22}: {v}")
        if not self.by_exit.empty:
            lines += ["", "=== By exit reason ===", self.by_exit.to_string(index=False)]
        if not self.by_side.empty:
            lines += ["", "=== By side ===", self.by_side.to_string(index=False)]
        d = self.days
        if not d.empty:
            lines += ["", "=== Funnel (avg per day) ===",
                      f"  candidates passing filters : {d['passed_filters'].mean():.1f}",
                      f"  watchlist                  : {d['watchlist_n'].mean():.1f}",
                      f"  passed RVOL                : {d['rvol_pass_n'].mean():.1f}",
                      f"  trades                     : {d['trades'].mean():.2f}",
                      f"  days with a trade          : {(d['trades'] > 0).mean() * 100:.0f}%",
                      f"  bias mix                   : {d['bias'].value_counts().to_dict()}"]
        return "\n".join(lines)


class Backtester:
    def __init__(self, bars: Dict[str, pd.DataFrame], cfg: Config = Config(),
                 daily: Optional[Dict[str, pd.DataFrame]] = None,
                 meta: Optional[Dict[str, StockMeta]] = None,
                 index_bars: Optional[pd.DataFrame] = None,
                 bias_series: Optional[Dict[date, float]] = None,
                 news: Optional[Set[Tuple[date, str]]] = None,
                 events: Optional[Set[Tuple[date, str]]] = None,
                 compound: bool = False):
        self.cfg = cfg
        self.strategy = get_strategy(cfg.strategy)
        self.bars = {s: b for s, b in bars.items() if not b.empty}
        daily = daily or {}
        self.daily = {s: daily[s] if s in daily and not daily[s].empty else to_daily(b) for s, b in self.bars.items()}
        self.meta = meta or {}
        self.index_daily = to_daily(index_bars) if index_bars is not None and not index_bars.empty else None
        self.bias_series = bias_series or {}
        self.news = news or set()
        self.events = events or set()
        self.compound = compound
        self._prepare()

    def with_config(self, cfg: Config) -> "Backtester":
        """The same data under another Config (e.g. another strategy), without redoing the
        indicators unless their settings differ."""
        other = copy.copy(self)
        other.cfg, other.strategy = cfg, get_strategy(cfg.strategy)
        used = ("ema_fast", "ema_slow", "atr_period", "avg_5m_vol_lookback_days", "market_open", "or_minutes")
        if any(getattr(cfg, k) != getattr(self.cfg, k) for k in used):
            other._prepare()
        return other

    # ---------- precompute indicators per symbol ----------
    def _prepare(self):
        c = self.cfg
        self.ind: Dict[str, pd.DataFrame] = {}
        self.or_vol_hist: Dict[str, pd.Series] = {}
        self.by_day: Dict[str, Dict[pd.Timestamp, pd.DataFrame]] = {}
        self._cands: Dict[pd.Timestamp, list] = {}       # candidates per day, before filters and scores
        for s, b in self.bars.items():
            df = b.copy()
            df["vwap"] = session_vwap(df)
            df["ema_f"] = ema(df["close"], c.ema_fast)
            df["ema_s"] = ema(df["close"], c.ema_slow)
            df["atr5"] = atr(df, c.atr_period)
            day = df.index.normalize()
            # average 5-min bar volume over the previous N sessions (no look-ahead)
            mean_bar_vol = df["volume"].groupby(day).mean()
            avg_prev = mean_bar_vol.shift(1).rolling(c.avg_5m_vol_lookback_days, min_periods=5).mean()
            df["avg5"] = avg_prev.reindex(day).values
            self.ind[s] = df
            self.by_day[s] = dict(iter(df.groupby(day)))
            # opening-range volume per day, for RVOL
            tod = df.index - day
            or_mask = (tod >= timedelta(hours=c.market_open.hour, minutes=c.market_open.minute)) & \
                      (tod < timedelta(hours=c.market_open.hour, minutes=c.market_open.minute + c.or_minutes))
            self.or_vol_hist[s] = df.loc[or_mask, "volume"].groupby(day[or_mask]).sum()

    # ---------- Step 1 ----------
    def _bias_for(self, d: pd.Timestamp, candidates) -> Tuple[str, float]:
        if d.date() in self.bias_series:
            chg = self.bias_series[d.date()]
        elif self.index_daily is not None and d in self.index_daily.index:
            i = self.index_daily.index.get_loc(d)
            if i == 0:
                return NEUTRAL, np.nan
            chg = (self.index_daily["open"].iloc[i] / self.index_daily["close"].iloc[i - 1] - 1) * 100
        else:
            gaps = [c.gap_pct for c in candidates if c is not None]
            chg = float(np.median(gaps)) if gaps else np.nan
        return market_bias(chg, self.cfg), chg

    def _candidates(self, d: pd.Timestamp) -> list:
        """Every stock that has data on day `d` and enough history before it."""
        if d in self._cands:
            return self._cands[d]
        out = []
        for s, days in self.by_day.items():
            dd = self.daily[s]
            hist = dd[dd.index < d]
            today = days.get(d)
            if today is None or len(hist) < 21:
                continue
            m = self.meta.get(s, StockMeta())
            m = StockMeta(sector=m.sector, in_ban_list=m.in_ban_list, in_asm_gsm=m.in_asm_gsm,
                          circuit_band_pct=m.circuit_band_pct,
                          has_news=(d.date(), s) in self.news,
                          event_pending=(d.date(), s) in self.events)
            cand = build_candidate(s, hist, today["open"].iloc[0], m, self.cfg)
            if cand:
                out.append(cand)
        self._cands[d] = out
        return out

    def run(self, start: Optional[str] = None, end: Optional[str] = None, live: bool = False) -> BacktestResult:
        """live=True (paper trading): trades still open on the last day are returned
        in `open_positions` instead of being closed at the last price."""
        c = self.cfg
        journal = Journal(c)
        all_days = sorted(set().union(*[set(df.index.normalize().unique()) for df in self.ind.values()]))
        if start:
            all_days = [d for d in all_days if d >= pd.Timestamp(start)]
        if end:
            all_days = [d for d in all_days if d <= pd.Timestamp(end)]
        equity = c.capital
        day_rows, eq_points = [], []
        last_day, open_trades = {}, {}

        for d in all_days:
            # ---------- Phase 1: pre-market ----------
            cands = self._candidates(d)
            if not cands:
                continue
            bias, bias_chg = self._bias_for(d, cands)
            sectors = sector_trends_from_gaps(cands, c)
            wl, rejects = build_watchlist(cands, bias, sectors, c, return_rejects=True)

            # ---------- Phase 2: opening range + RVOL ----------
            active: Dict[str, Tuple[object, OpeningRange, pd.DataFrame]] = {}
            for cand in wl:
                today = self.by_day[cand.symbol][d]
                orng = opening_range(today, c)
                if orng is None:
                    continue
                hist = self.or_vol_hist[cand.symbol]
                past = hist[hist.index < d].tail(c.rvol_lookback_days)
                orng.rvol = orng.volume / past.mean() if len(past) >= 5 and past.mean() > 0 else np.nan
                if np.isnan(orng.rvol) or orng.rvol < c.min_rvol:
                    continue
                active[cand.symbol] = (cand, orng, today)

            # ---------- Phases 3-5: walk the bars ----------
            capital_today = equity if self.compound else c.capital
            limits = DailyLimits(c, capital_today)
            open_trades: Dict[str, Trade] = {}
            pending: Dict[str, dict] = {}
            day_trades: List[Trade] = []
            skips: Dict[str, str] = {}

            timeline = sorted(set().union(*[set(v[2].index) for v in active.values()])) if active else []
            entry_start = d + timedelta(hours=c.entry_start.hour, minutes=c.entry_start.minute)
            entry_end = d + timedelta(hours=c.entry_end.hour, minutes=c.entry_end.minute)

            for t in timeline:
                for s, (cand, orng, today) in active.items():
                    if t not in today.index:
                        continue
                    row = today.loc[t]

                    # (a) fill an order signalled on the previous bar, at this bar's open
                    if s in pending:
                        p = pending.pop(s)
                        tr = self._open_trade(s, p, row["open"], t, cand, orng, limits, open_trades, capital_today)
                        if isinstance(tr, Trade):
                            open_trades[s] = tr
                        elif tr:
                            skips[s] = tr

                    # (b) manage an open trade on this bar
                    tr = open_trades.get(s)
                    if tr is not None:
                        tr.on_bar(t, row["open"], row["high"], row["low"], row["close"],
                                  row["vwap"], row["ema_f"], c)
                        if not tr.is_open:
                            limits.record_closed(tr.net_pnl(c))
                            journal.log(tr)
                            day_trades.append(tr)
                            del open_trades[s]
                        continue

                    # (c) look for a new signal on this bar's close
                    if not (entry_start <= t < entry_end) or limits.halted:
                        continue
                    if s in limits.symbols_traded and c.one_trade_per_stock_per_day:
                        continue
                    atr_ext = row["atr5"] if c.extension_atr_source == "5m" else cand.atr14
                    bc = BarContext(row["close"], row["high"], row["low"], row["volume"], row["vwap"],
                                    row["ema_f"], row["ema_s"], row["avg5"], atr_ext)
                    seen = today.iloc[: today.index.get_loc(t) + 1]          # nothing after this candle
                    signal = self.strategy.signal(Snapshot(bc, seen, orng, bias, cand), c)
                    if signal is None:
                        continue
                    why = skip_reason(signal.side, bc, orng, cand.prev_close, cand.meta.circuit_band_pct,
                                      cand.meta.event_pending, c, signal.level, signal.level is not None)
                    if why:
                        skips[s] = why
                        continue
                    sig = {"side": signal.side, "signal": signal, "time": t}
                    if c.fill_on_next_open:
                        pending[s] = sig
                    else:
                        tr = self._open_trade(s, sig, row["close"], t, cand, orng, limits, open_trades, capital_today)
                        if isinstance(tr, Trade):
                            open_trades[s] = tr
                        elif tr:
                            skips[s] = tr

            last_day = {"date": d.date(), "bias": bias, "bias_change_pct": bias_chg,
                        "watchlist": wl, "active": {s: v[1] for s, v in active.items()},
                        "halted": limits.halted, "skips": dict(skips), "pending": dict(pending)}
            is_last = d == all_days[-1]
            # data ended before square-off: close at the last available price
            for s, tr in list(open_trades.items()):
                if live and is_last:
                    continue
                last = active[s][2].iloc[-1]
                tr.force_close(active[s][2].index[-1], last["close"], "eod", c)
                limits.record_closed(tr.net_pnl(c))
                journal.log(tr)
                day_trades.append(tr)

            day_pnl = sum(tr.net_pnl(c) for tr in day_trades)
            equity += day_pnl
            eq_points.append((d, equity))
            day_rows.append({
                "date": d.date(), "bias": bias, "bias_change_pct": round(bias_chg, 2) if bias_chg == bias_chg else None,
                "passed_filters": len(cands) - len(rejects),
                "watchlist": ",".join(f"{w.symbol}({w.score})" for w in wl), "watchlist_n": len(wl),
                "rvol_pass": ",".join(f"{s}({v[1].rvol:.1f})" for s, v in active.items()), "rvol_pass_n": len(active),
                "trades": len(day_trades), "net_pnl": round(day_pnl, 2),
                "halted": limits.halted, "skips": "; ".join(f"{k}: {v}" for k, v in skips.items()),
            })

        tdf = journal.to_frame()
        eq = pd.Series(dict(eq_points), name="equity")
        res = BacktestResult(tdf, pd.DataFrame(day_rows), summary_stats(tdf, c.capital), weekly_stats(tdf),
                             breakdown(tdf, "exit_reason"), breakdown(tdf, "side"), eq)
        if all_days and live:
            res.open_positions = [tr for tr in open_trades.values() if tr.is_open]
        res.last_day = last_day if all_days else {}
        res.closed_trades = journal.trades
        res.strategy = c.strategy
        return res

    # ---------- Steps 12-14 at the moment of entry ----------
    def _open_trade(self, s, sig, raw_price, t, cand, orng, limits, open_trades, capital):
        c = self.cfg
        side = sig["side"]
        # a stop trailed past entry locks in profit, so it carries no risk
        open_risk = sum(tr.remaining * max(0.0, (tr.entry - tr.stop) * (1 if tr.is_long else -1))
                        for tr in open_trades.values())
        ok, why = limits.can_trade(s, open_risk)
        if not ok:
            return why
        entry = apply_slippage(raw_price, is_buy=(side == "BUY"), cfg=c)
        stop = pick_stop(side, entry, sig["signal"].stops, c)
        if stop is None:
            return "no sensible stop"
        target = sig["signal"].target
        if target is not None and (target - entry) * (1 if side == "BUY" else -1) < c.min_reward_r * abs(entry - stop):
            return "target too close for the risk"
        margin_used = sum(tr.remaining * tr.entry for tr in open_trades.values())
        qty = position_size(capital, entry, stop, c, margin_in_use=margin_used)
        if qty < 1:
            return "size < 1 share"
        ok, why = limits.can_trade(s, open_risk, qty * abs(entry - stop))
        if not ok:
            return why
        tg = Targets(target, target, abs(entry - stop)) if c.target_vwap else targets(side, entry, stop, c)
        limits.record_entry(s)
        return Trade(symbol=s, side=side, entry_time=t, entry=entry, stop=stop, qty=qty,
                     t1=tg.t1, t2=tg.t2, score=cand.score, setup=c.strategy, target_vwap=c.target_vwap,
                     notes=f"ORH {orng.high:.2f} ORL {orng.low:.2f} RVOL {orng.rvol:.2f}")
