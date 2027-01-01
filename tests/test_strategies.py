"""The selectable strategies: entry rules, stops, the VWAP target, and the comparison."""
from datetime import datetime, time

import pandas as pd
import pytest

from intraday import Backtester
from intraday.compare import compare
from intraday.data import synthetic_market
from intraday.manager import DailyLimits, Trade
from intraday.notify import entry_email, exit_email
from intraday.journal import Journal
from intraday.premarket import BEARISH, BULLISH, NEUTRAL, Candidate
from intraday.signals import BarContext, OpeningRange
from intraday.strategies import STRATEGIES, Signal, Snapshot, get_strategy, strategy_config

BARS, NIFTY, META = synthetic_market(n_stocks=15, n_days=70, seed=5)
BT = Backtester(BARS, strategy_config(), meta=META, index_bars=NIFTY)
CAND = Candidate("X", 100, 99, prev_high=101, prev_low=97, avg_vol_20d=2e6, avg_turnover_20d=1e9, atr14=2)


def snap(rows, bias=NEUTRAL, vwap=100.0, fast=100.2, slow=100.0, volume=3000, atr=0.4, mirror=False):
    """rows: (open, high, low, close). mirror=True flips prices around 100 to test the short side."""
    if mirror:
        rows = [(200 - o, 200 - l, 200 - h, 200 - c) for o, h, l, c in rows]
        vwap, fast, slow = 200 - vwap, 200 - fast, 200 - slow
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"],
                      index=pd.date_range("2026-06-01 09:15", periods=len(rows), freq="5min"))
    df["vwap"] = vwap
    o, h, l, c = rows[-1]
    return Snapshot(BarContext(c, h, l, volume, vwap, fast, slow, 1500, atr), df, OpeningRange(102, 98, 1, 2), bias, CAND)


def check(name, rows, side, against, **kw):
    """The setup fires, its mirror image fires the other way, and the wrong bias blocks both."""
    st, cfg = get_strategy(name), strategy_config(name)
    other = {"BUY": "SELL", "SELL": "BUY"}[side]
    a, b = st.signal(snap(rows, **kw), cfg), st.signal(snap(rows, mirror=True, **kw), cfg)
    assert a.side == side and b.side == other
    assert st.signal(snap(rows, bias=against, **kw), cfg) is None
    return a, b


TREND = [(100.5, 101, 100.4, 100.8)] * 6


def test_vwap_pullback():
    a, b = check("vwap_pullback", TREND + [(100.1, 100.5, 100.05, 100.4)], "BUY", BEARISH)
    assert a.stops == pytest.approx({"swing": 100.05, "swing_buffer": 99.85})
    assert b.stops == pytest.approx({"swing": 99.95, "swing_buffer": 100.15})
    st, cfg = get_strategy("vwap_pullback"), strategy_config("vwap_pullback")
    assert st.signal(snap(TREND + [(100.3, 100.6, 100.25, 100.5)]), cfg) is None            # never reached VWAP
    assert st.signal(snap(TREND + [(100.5, 100.6, 100.05, 100.4)]), cfg) is None            # closed down
    assert st.signal(snap(TREND[:3] + [(100, 100, 99, 99.5)] + TREND[:2] + [(100.1, 100.5, 100.05, 100.4)]), cfg) is None
    assert st.signal(snap(TREND[:3] + [(100.1, 100.5, 100.05, 100.4)]), cfg) is None        # too early in the day


def test_prev_day_breakout():
    st, cfg = get_strategy("prev_day_breakout"), strategy_config("prev_day_breakout")
    rows = [(100.5, 100.9, 100.4, 100.8), (100.8, 101.6, 100.7, 101.5)]
    a = st.signal(snap(rows), cfg)
    assert a.side == "BUY" and a.level == 101 and a.stops["swing"] == 100.7
    assert st.signal(snap(rows, bias=BEARISH), cfg) is None and st.signal(snap(rows, volume=2000), cfg) is None
    assert st.signal(snap(rows[1:] * 2), cfg) is None                                        # already above: not a fresh break
    down = [(97.5, 97.6, 97.1, 97.2), (97.2, 97.3, 96.4, 96.5)]
    b = st.signal(snap(down, fast=99, slow=100), cfg)
    assert b.side == "SELL" and b.level == 97 and b.stops["swing"] == 97.3
    assert st.signal(snap(down, fast=99, slow=100, bias=BULLISH), cfg) is None


def test_vwap_reversion():
    rows = [(99, 99, 98.2, 98.3), (98.3, 98.4, 98, 98.1), (98.1, 98.7, 98.1, 98.6)]
    a, b = check("vwap_reversion", rows, "BUY", BULLISH)
    assert a.target == 100 and a.level is None and a.stops["swing"] == 98 and b.stops["swing"] == 102
    st, cfg = get_strategy("vwap_reversion"), strategy_config("vwap_reversion")
    assert st.signal(snap(rows, vwap=99.3), cfg) is None                                     # less than 2 ATR away
    assert st.signal(snap(rows[:2] + [(98.1, 98.4, 98.1, 98.3)]), cfg) is None               # no turn yet


def test_vwap_target_trade():
    cfg = strategy_config("vwap_reversion", include_costs=False, slippage_pct=0)
    def trade(side="BUY"):
        lo = side == "BUY"
        return Trade("X", side, datetime(2026, 6, 1, 10, 5), 98.6 if lo else 101.4, 98 if lo else 102, 100, 100, 100,
                     setup="vwap_reversion", target_vwap=True)
    at = datetime(2026, 6, 1, 10, 10)
    t = trade()
    t.on_bar(at, 98.6, 99.9, 98.5, 99.8, vwap=99.9, ema_fast=99, cfg=cfg)
    assert t.is_open and not t.t1_hit and t.stop == 98                # wrong side of VWAP is where it starts
    t.on_bar(at, 99.8, 100.4, 99.7, 100.1, vwap=99.9, ema_fast=99, cfg=cfg)
    assert t.exit_reason() == "vwap_target" and t.avg_exit() == 100.1
    s = trade("SELL")
    s.on_bar(at, 101, 101.2, 99.9, 100, vwap=100.1, ema_fast=99, cfg=cfg)
    assert s.exit_reason() == "vwap_target"
    x = trade()
    x.on_bar(at, 98.6, 100.5, 97.9, 100.4, vwap=99.9, ema_fast=99, cfg=cfg)
    assert x.exit_reason() == "stop"                                  # stop first if both could have happened
    j = Journal(cfg); j.log(t)
    assert "VWAP" in entry_email(t, NEUTRAL, 1e5)[1] and "Reached VWAP" in exit_email(t, j.rows[0], 0, 1, 1e5)[1]


def test_target_must_be_worth_the_risk():
    bt = BT.with_config(strategy_config("vwap_reversion"))
    def opened(target):
        sig = {"side": "BUY", "signal": Signal("BUY", {"swing": 99}, target=target)}
        return bt._open_trade("X", sig, 100, datetime(2026, 6, 1, 10, 5), CAND, OpeningRange(102, 98, 1, 2),
                              DailyLimits(bt.cfg, 1e5), {}, 1e5)
    assert opened(100.5) == "target too close for the risk"
    assert opened(102).setup == "vwap_reversion" and opened(102).target_vwap


def test_strategy_config():
    c = strategy_config("vwap_reversion", capital=5, min_rvol=2.0)
    assert (c.strategy, c.target_vwap, c.entry_start, c.capital, c.min_rvol) == ("vwap_reversion", True, time(10), 5, 2.0)
    assert strategy_config().strategy == "orb" and not strategy_config().target_vwap
    with pytest.raises(ValueError, match="orb"):
        get_strategy("nope")


def test_compare_matches_separate_runs_and_rules():
    table, results = compare(BT)
    assert table["strategy"].tolist() == list(STRATEGIES)
    assert (table["early_trades"] + table["late_trades"] == table["trades"]).all() and table["trades"].sum() > 20
    for name, res in results.items():
        cfg = strategy_config(name)
        alone = Backtester(BARS, cfg, meta=META, index_bars=NIFTY).run().trades      # sharing data changes nothing
        pd.testing.assert_frame_equal(alone, res.trades)
        t = res.trades
        assert set(t["setup"]) <= {name}
        if not t.empty:
            assert t.groupby("date").size().max() <= cfg.max_trades_per_day
            assert (pd.to_datetime(t["entry_time"]).dt.time >= cfg.entry_start).all()


@pytest.mark.parametrize("name", list(STRATEGIES))
def test_no_look_ahead(name):
    """Removing later candles never changes a trade that was already entered."""
    trades = BT.with_config(strategy_config(name)).run().trades
    for r in trades.iloc[::max(1, len(trades) // 3)].head(3).itertuples():
        day, at = str(pd.Timestamp(r.date).date()), pd.Timestamp(r.entry_time)
        cut = {s: b[b.index <= at] for s, b in BARS.items()}
        res = Backtester(cut, strategy_config(name), meta=META, index_bars=NIFTY).run(day, day, live=True)
        got = {(t.symbol, t.entry_time, round(t.entry, 2), round(t.initial_stop, 2), t.qty)
               for t in res.open_positions + res.closed_trades}
        assert (r.symbol, at, r.entry, r.initial_stop, r.qty) in got
