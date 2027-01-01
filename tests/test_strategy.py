from datetime import datetime

import pandas as pd
import pytest

from intraday import Backtester, Config
from intraday.data import load_meta, synthetic_market
from intraday.journal import summary_stats
from intraday.manager import DailyLimits, Trade
from intraday.premarket import (BEARISH, BULLISH, NEUTRAL, Candidate, StockMeta, build_watchlist,
                                market_bias, passes_filters, score_candidate)
from intraday.risk import choose_stop, position_size, targets
from intraday.strategies import Signal
from intraday.signals import BarContext, OpeningRange, entry_signal, skip_reason

CFG = Config(include_costs=False, slippage_pct=0.0)


def cand(**kw):
    base = dict(symbol="X", price=500, prev_close=495, prev_high=502, prev_low=490,
                avg_vol_20d=2e6, avg_turnover_20d=1e9, atr14=12.5, meta=StockMeta(sector="IT"))
    base.update(kw)
    return Candidate(**base)


def test_market_bias():
    assert market_bias(0.6) == BULLISH
    assert market_bias(-0.6) == BEARISH
    assert market_bias(0.5) == NEUTRAL and market_bias(-0.2) == NEUTRAL


def test_filters():
    assert passes_filters(cand(), CFG)[0]
    assert not passes_filters(cand(meta=StockMeta(in_ban_list=True)), CFG)[0]
    assert not passes_filters(cand(meta=StockMeta(circuit_band_pct=5)), CFG)[0]
    assert not passes_filters(cand(avg_vol_20d=9e5), CFG)[0]
    assert not passes_filters(cand(avg_turnover_20d=4e8), CFG)[0]
    assert not passes_filters(cand(price=90, prev_close=90, atr14=2), CFG)[0]
    assert not passes_filters(cand(atr14=5), CFG)[0]        # ATR 1% < 1.5%


def test_score():
    c = cand(price=507, prev_close=500, prev_high=505, meta=StockMeta(sector="IT", has_news=True))
    # gap 1.4% (+2), news (+2), sector with bias (+1), near PDH (+1), ATR 2.47% (+1)
    assert score_candidate(c, BULLISH, {"IT": BULLISH}, CFG) == 7


def test_watchlist_top_n():
    cs = [cand(symbol=f"S{i}", price=500 + i * 3, prev_close=500) for i in range(10)]
    wl = build_watchlist(cs, NEUTRAL, {}, CFG.with_(watchlist_size=3))
    assert len(wl) == 3


def test_entry_signal():
    orng = OpeningRange(high=100, low=98, volume=1, rvol=2)
    bar = BarContext(close=100.5, high=100.6, low=99.9, volume=3000, vwap=99.5,
                     ema_fast=99.8, ema_slow=99.5, avg_5m_vol=1500, atr_ext=0.5)
    assert entry_signal(bar, orng, NEUTRAL, CFG) == "BUY"
    assert entry_signal(bar, orng, BEARISH, CFG) is None
    weak = BarContext(**{**bar.__dict__, "volume": 2000})          # 1.33x < 1.5x
    assert entry_signal(weak, orng, NEUTRAL, CFG) is None
    short = BarContext(close=97.5, high=98.2, low=97.4, volume=3000, vwap=98.5,
                       ema_fast=98.0, ema_slow=98.4, avg_5m_vol=1500, atr_ext=0.5)
    assert entry_signal(short, orng, NEUTRAL, CFG) == "SELL"
    assert entry_signal(short, orng, BULLISH, CFG) is None


def test_skip_too_extended_and_circuit():
    orng = OpeningRange(high=100, low=98, volume=1, rvol=2)
    bar = BarContext(close=101, high=101, low=100, volume=1, vwap=99, ema_fast=1, ema_slow=0,
                     avg_5m_vol=1, atr_ext=0.5)
    assert skip_reason("BUY", bar, orng, 95, 20, False, CFG) == "too extended from breakout"
    bar2 = BarContext(**{**bar.__dict__, "close": 100.5, "atr_ext": 1.0})
    assert skip_reason("BUY", bar2, orng, 92, 10, False, CFG) == "near upper circuit"   # upper 101.2
    assert skip_reason("BUY", bar2, orng, 95, 20, True, CFG) == "event pending"
    assert skip_reason("BUY", bar2, orng, 95, 20, False, CFG) is None


def test_stop_and_size():
    # ORL 98, candle low 99.6 -> tighter = 99.6 (risk 0.4% >= 0.25%)
    assert choose_stop("BUY", 100, 101, 98, 100.5, 99.6, CFG) == 99.6
    # candle low 99.9 is only 0.1% away -> not sensible, use ORL
    assert choose_stop("BUY", 100, 101, 98, 100.5, 99.9, CFG) == 98
    # both stops > 2.5% away -> skip
    assert choose_stop("BUY", 100, 101, 96, 100.5, 97, CFG) is None
    assert choose_stop("SELL", 100, 101, 98, 100.6, 99.5, CFG) == 100.6
    assert position_size(100_000, 500, 495, CFG) == 200                   # 1000 / 5
    assert position_size(100_000, 500, 499.9, CFG) == 1000                # capped by 5x leverage
    tg = targets("BUY", 100, 98, CFG)
    assert (tg.t1, tg.t2) == (103, 105)
    tg = targets("SELL", 100, 102, CFG)
    assert (tg.t1, tg.t2) == (97, 95)


def T(side="BUY"):
    t = datetime(2025, 1, 1, 10, 0)
    if side == "BUY":
        return Trade("X", "BUY", t, entry=100, stop=98, qty=100, t1=103, t2=105)
    return Trade("X", "SELL", t, entry=100, stop=102, qty=100, t1=97, t2=95)


def test_trade_t1_then_t2():
    tr = T()
    tr.on_bar(datetime(2025, 1, 1, 10, 5), 100, 103.2, 99.5, 102.5, vwap=100, ema_fast=101, cfg=CFG)
    assert tr.t1_hit and tr.remaining == 50
    assert tr.stop == 101            # moved to entry, then trailed to the 9 EMA
    tr.on_bar(datetime(2025, 1, 1, 10, 10), 102.5, 105.5, 102, 105, vwap=100.5, ema_fast=102, cfg=CFG)
    assert not tr.is_open
    assert tr.gross_pnl() == pytest.approx(50 * 3 + 50 * 5)


def test_trade_stop_first_and_gap_through():
    tr = T()
    tr.on_bar(datetime(2025, 1, 1, 10, 5), 97, 103.5, 96, 99, vwap=100, ema_fast=100, cfg=CFG)
    assert not tr.is_open and tr.fills[0].price == 97 and tr.fills[0].reason == "stop"


def test_trade_vwap_exit_and_time_exit():
    tr = T()
    tr.on_bar(datetime(2025, 1, 1, 10, 5), 100, 100.5, 99, 99.2, vwap=99.5, ema_fast=100, cfg=CFG)
    assert tr.exit_reason() == "vwap" and tr.avg_exit() == 99.2
    tr = T("SELL")
    tr.on_bar(datetime(2025, 1, 1, 15, 10), 99, 99.5, 98.5, 99, vwap=100, ema_fast=100, cfg=CFG)
    assert tr.exit_reason() == "time" and tr.gross_pnl() == pytest.approx(100)


def test_daily_limits():
    lim = DailyLimits(CFG, 100_000)
    for s in "ABC":
        assert lim.can_trade(s)[0]
        lim.record_entry(s)
        lim.record_closed(-500)
    assert lim.halted                                     # 3 losers
    assert not lim.can_trade("D")[0]
    lim = DailyLimits(CFG, 100_000)
    lim.record_entry("A"); lim.record_closed(-2600)      # 2.6% > 2.5%
    assert lim.halted and lim.can_trade("B")[1] == "daily loss limit"
    lim = DailyLimits(CFG, 100_000)
    lim.record_entry("A")
    assert lim.can_trade("A")[1] == "already traded this stock today"


def test_daily_loss_cap_counts_the_new_trade():
    lim = DailyLimits(CFG, 100_000)
    lim.record_entry("A"); lim.record_closed(-1000); lim.record_entry("B")
    assert lim.can_trade("C", 1000, 500)[0]              # exactly 2.5% is allowed
    assert lim.can_trade("C", 1000, 1000)[1] == "could exceed daily loss limit"


def test_locked_in_profit_is_not_open_risk():
    bt = Backtester({}, CFG)
    lim = DailyLimits(CFG, 100_000)
    orng, sig = OpeningRange(100, 98, 1, 2), {"side": "BUY", "signal": Signal("BUY", {"candle": 99})}
    def opened(stop):
        tr = T(); tr.qty = tr.remaining = 1000; tr.stop = stop
        return bt._open_trade("Y", sig, 100, tr.entry_time, cand(), orng, lim, {"X": tr}, 100_000)
    assert opened(98) == "could exceed daily loss limit"  # Rs 2000 at risk + Rs 1000 new
    assert isinstance(opened(102), Trade)                  # stop trailed past entry


def test_meta_flags(tmp_path):
    p = tmp_path / "m.csv"
    p.write_text("symbol,sector,in_ban_list,in_asm_gsm,circuit_band_pct\nA,IT,True,no,10\nB,,,No,\nC,IT,yes,0,20\n")
    m = load_meta(str(p))
    assert [(m[s].in_ban_list, m[s].in_asm_gsm) for s in "ABC"] == [(True, False), (False, False), (True, False)]
    assert m["B"].sector == "UNKNOWN" and m["B"].circuit_band_pct == 20 and m["A"].circuit_band_pct == 10
    p.write_text("symbol,in_ban_list\nA,maybe\n")
    with pytest.raises(ValueError, match="in_ban_list"):
        load_meta(str(p))


def test_expectancy_formula():
    df = pd.DataFrame({"net_pnl": [300, 300, -100, -100, -100], "r_multiple": [3, 3, -1, -1, -1],
                       "side": ["BUY"] * 5, "costs": [0] * 5})
    s = summary_stats(df)
    assert s["win_rate_pct"] == 40 and s["expectancy_rs"] == pytest.approx(0.4 * 300 - 0.6 * 100)
    assert s["worth_continuing"]


def test_backtest_runs_and_respects_rules():
    bars, nifty, meta = synthetic_market(n_stocks=12, n_days=60, seed=3)
    res = Backtester(bars, Config(), meta=meta, index_bars=nifty).run()
    t = res.trades
    assert len(res.days) > 0
    if not t.empty:
        assert t.groupby("date").size().max() <= Config().max_trades_per_day
        assert not t.duplicated(["date", "symbol"]).any()
        times = pd.to_datetime(t["entry_time"]).dt.time
        assert (times >= Config().entry_start).all()
        assert (pd.to_datetime(t["exit_time"]).dt.time <= Config().square_off).all()
