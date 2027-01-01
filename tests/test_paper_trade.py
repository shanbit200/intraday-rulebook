"""The live paper-trading loop, on synthetic candles with a fake clock and a fake Dhan."""
import http.client
import json
import sys
from datetime import timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

import paper_trade
from intraday import Backtester, Config, dhan
from intraday.data import synthetic_market, to_daily
from intraday.dhan import DhanClient, DhanError
from intraday.strategies import strategy_config

BARS, NIFTY, META = synthetic_market(n_stocks=15, n_days=90, seed=5, start="2026-06-01")
DAILY = {s: to_daily(b) for s, b in BARS.items()}
FULL = Backtester(BARS, Config(), meta=META, index_bars=NIFTY).run().trades


def long_trade():
    """A trade that stays open for at least 25 minutes."""
    held = pd.to_datetime(FULL["exit_time"]) - pd.to_datetime(FULL["entry_time"])
    return FULL[held >= timedelta(minutes=25)].iloc[0]


class FakeClient:
    """Serves candles as Dhan would; what fails is decided by `fail(symbol)`."""

    def __init__(self, fail=lambda s: False):
        self.fail = fail

    def load_daily(self, syms, start, end):
        return {s: DAILY[s][DAILY[s].index <= end] for s in syms}

    def load_intraday(self, syms, start, end):
        out = {}
        for s in syms:
            last = end if self.fail(s) else end + timedelta(days=1)     # failed: cached past days only
            out[s] = BARS[s][(BARS[s].index >= start) & (BARS[s].index < last)]
        return out

    def intraday(self, s, start, end):
        if self.fail(s):
            raise DhanError("down")
        return NIFTY[(NIFTY.index >= start) & (NIFTY.index < end + timedelta(days=1))]


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for k in ("DATABASE_URL", "GSHEET_URL", "SMTP_USER", "STRATEGY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(paper_trade.cycle, "bars", {})
    monkeypatch.setattr(paper_trade.cycle, "bias", {}, raising=False)


def run_cycles(client, day, times):
    """Run one cycle at each time; returns the (symbol, entry_time) pairs seen, open or closed."""
    daily = client.load_daily(list(BARS), None, day - timedelta(days=1))
    watch, seen, res = [], set(), None
    for i, now in enumerate(times):
        client.now = now
        w, res = paper_trade.cycle(client, list(BARS), watch, daily, META, Config(), day, now, None, seen, i == 0)
        watch = w or watch
    return sorted([(t.symbol, t.entry_time) for t in res.closed_trades + res.open_positions]), watch, res


def run_main(monkeypatch, client, day, start, square_off, args=("--email", "off")):
    clock = SimpleNamespace(now=start)
    client.clock = clock
    monkeypatch.setattr(paper_trade, "ist_now", lambda: clock.now)
    monkeypatch.setattr(paper_trade, "_time", SimpleNamespace(
        sleep=lambda s: setattr(clock, "now", clock.now + timedelta(seconds=s))))
    monkeypatch.setattr(paper_trade, "DhanClient", lambda: client)
    monkeypatch.setattr(paper_trade, "NIFTY_200_SAMPLE", list(BARS))
    monkeypatch.setattr(paper_trade, "load_meta", lambda p: META)
    monkeypatch.setattr(paper_trade, "strategy_config",
                        lambda name, **kw: strategy_config(name, **kw, square_off=square_off.time()))
    monkeypatch.setattr(sys, "argv", ["paper_trade.py", *args])
    paper_trade.main()
    return clock.now


@pytest.mark.parametrize("last_candle_fails", [False, True])
def test_squared_off_trade_reaches_the_journal(monkeypatch, last_candle_fails):
    t = long_trade()
    square_off = pd.Timestamp(t["entry_time"]) + timedelta(minutes=10)
    client = FakeClient()
    if last_candle_fails:                                    # downloads fail on the first try after the close
        client.fail = lambda s: timedelta(minutes=5) <= client.clock.now - square_off < timedelta(minutes=10)
    end = run_main(monkeypatch, client, square_off.normalize(), square_off - timedelta(minutes=4), square_off)
    j = pd.read_csv("paper/journal.csv")
    assert j.set_index("symbol").loc[t["symbol"], "exit_reason"].endswith("time")
    assert end < square_off + timedelta(minutes=15)


def test_failed_download_keeps_the_trade():
    t = long_trade()
    entry = pd.Timestamp(t["entry_time"])
    day = entry.normalize()
    times = [entry + timedelta(minutes=m, seconds=20) for m in (5, 10, 15)] + [day + timedelta(hours=15, minutes=16)]
    ok, watch, _ = run_cycles(FakeClient(), day, times)
    paper_trade.cycle.bars, paper_trade.cycle.bias = {}, {}
    c = FakeClient()
    c.fail = lambda s: s == t["symbol"] and c.now == times[1]
    got, got_watch, res = run_cycles(c, day, times)
    assert (t["symbol"], entry) in got and got == ok and got_watch == watch and not res.open_positions


def test_symbol_failing_in_first_cycle_is_retried():
    t = long_trade()
    day = pd.Timestamp(t["entry_time"]).normalize()
    tries = []
    def fail(s):
        tries.append(s)
        return s == t["symbol"] and tries.count(s) == 1
    _, watch, _ = run_cycles(FakeClient(fail), day, [day + timedelta(hours=9, minutes=30, seconds=20)])
    assert t["symbol"] in watch


def test_bias_does_not_change_when_nifty_fails():
    # a day where the fallback (median gap) gives a different bias from Nifty's gap
    for day in NIFTY.index.normalize().unique()[30:]:
        times = [day + timedelta(hours=9, minutes=30, seconds=20), day + timedelta(hours=10, seconds=20)]
        for first_fails in (False, True):
            biases = []
            for only_nifty_fails in (False, True):
                paper_trade.cycle.bars, paper_trade.cycle.bias = {}, {}
                c = FakeClient(lambda s: s == "NIFTY" and only_nifty_fails)
                biases.append(run_cycles(c, day, times[:1])[2].last_day["bias"])
            if biases[0] == biases[1]:
                break
            paper_trade.cycle.bars, paper_trade.cycle.bias = {}, {}
            c = FakeClient()
            c.fail = lambda s: s == "NIFTY" and (c.now == times[0]) == first_fails
            assert run_cycles(c, day, times)[2].last_day["bias"] == biases[first_fails]
        else:
            return
    pytest.fail("no day in the sample separates the two bias sources")


@pytest.mark.parametrize("error", [TimeoutError("read timed out"), ConnectionResetError("reset"),
                                   http.client.IncompleteRead(b""), json.JSONDecodeError("bad", "", 0)])
def test_dropped_replies_are_retried_then_reported(monkeypatch, tmp_path, error):
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", "test")
    monkeypatch.setattr(dhan._time, "sleep", lambda s: None)
    calls = []

    class Reply:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self):
            calls.append(1)
            if len(calls) <= failures:
                raise error
            return b'{"ok": 1}'

    monkeypatch.setattr(dhan.urllib.request, "urlopen", lambda *a, **k: Reply())
    c = DhanClient(cache_dir=str(tmp_path), min_interval=0)
    failures = 2
    assert c._post("/x", {}) == {"ok": 1} and len(calls) == 3
    calls.clear(); failures = 99
    with pytest.raises(DhanError):
        c._post("/x", {}, retries=2)
    assert len(calls) == 3


def test_replay_leaves_the_journal_alone_unless_asked(monkeypatch):
    t = long_trade()
    day = pd.Timestamp(t["entry_time"]).normalize()
    pushed = []
    monkeypatch.setattr(paper_trade.gsheet, "configured", lambda: True)
    monkeypatch.setattr(paper_trade.gsheet, "push", pushed.append)
    later = pd.DataFrame([{"symbol": "LATER", "entry_time": str(day + timedelta(days=5)), "net_pnl": 1.0,
                           "side": "BUY", "r_multiple": 1.0, "costs": 0.0, "setup": "ORB"}])
    paper_trade.store.write_journal(later)
    args = ("--email", "off", "--date", str(day.date()))
    run_main(monkeypatch, FakeClient(), day, day, day + timedelta(hours=15, minutes=10), args)
    assert pd.read_csv("paper/journal.csv")["symbol"].tolist() == ["LATER"] and not pushed
    assert t["symbol"] in pd.read_csv("paper/replay/today.csv")["symbol"].tolist()
    run_main(monkeypatch, FakeClient(), day, day, day + timedelta(hours=15, minutes=10), args + ("--to-journal",))
    j = pd.read_csv("paper/journal.csv")["symbol"].tolist()
    assert t["symbol"] in j and j[-1] == "LATER"                      # kept in date order
    assert pushed[0]["day"]["total_trades"] == len(j) - 1             # totals as of the replayed day


@pytest.mark.parametrize("fails, marked", [(0, True), (2, True), (9, False)])
def test_summary_is_marked_sent_only_when_sent(monkeypatch, fails, marked):
    monkeypatch.setattr(paper_trade, "_time", SimpleNamespace(sleep=lambda s: None))
    day = pd.Timestamp(long_trade()["entry_time"]).normalize()
    _, _, res = run_cycles(FakeClient(), day, [day + timedelta(hours=15, minutes=16)])
    n = paper_trade.Notifier("summary", 100_000)
    tries = []
    n.mailer = SimpleNamespace(configured=True, send=lambda *a: tries.append(1) or len(tries) > fails)
    n.summary(res, day)
    assert (f"summary|{day.date()}|orb" in paper_trade.store.read_emailed()) == marked
    assert len(tries) == min(fails + 1, 3)
    n.summary(res, day)                                               # a re-run resends only if it never went out
    assert (len(tries) > min(fails + 1, 3)) == (not marked)


def test_strategy_choice_and_separate_records(monkeypatch):
    t = long_trade()
    day = pd.Timestamp(t["entry_time"]).normalize()
    close = day + timedelta(hours=15, minutes=10)
    old = {"symbol": "OLD", "entry_time": "2026-01-05 10:00:00", "net_pnl": 1.0, "side": "BUY", "r_multiple": 1.0, "costs": 0.0}
    paper_trade.store.write_journal(pd.DataFrame([{**old, "setup": "ORB"},          # from before strategies existed
                                                  {**old, "symbol": t["symbol"], "entry_time": str(t["entry_time"]),
                                                   "setup": "vwap_pullback"}]))      # same stock and time, other strategy
    args = ("--email", "off", "--date", str(day.date()), "--to-journal")
    pushed = []
    monkeypatch.setattr(paper_trade.gsheet, "configured", lambda: True)
    monkeypatch.setattr(paper_trade.gsheet, "push", pushed.append)
    run_main(monkeypatch, FakeClient(), day, day, close, args)
    orb, other = paper_trade.store.read_journal("orb"), paper_trade.store.read_journal("vwap_pullback")
    assert {"OLD", t["symbol"]} <= set(orb["symbol"]) and other["symbol"].tolist() == [t["symbol"]]
    assert pushed[-1]["day"]["strategy"] == "orb" and pushed[-1]["day"]["total_trades"] == len(orb)

    monkeypatch.setenv("STRATEGY", "vwap_reversion")
    run_main(monkeypatch, FakeClient(), day, day, close, args)
    assert pushed[-1]["day"]["strategy"] == "vwap_reversion"
    run_main(monkeypatch, FakeClient(), day, day, close, args + ("--strategy", "prev_day_breakout"))
    assert pushed[-1]["day"]["strategy"] == "prev_day_breakout"        # the option beats .env
    monkeypatch.setenv("STRATEGY", "nope")
    with pytest.raises(SystemExit):
        run_main(monkeypatch, FakeClient(), day, day, close, args)
