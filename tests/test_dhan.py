"""Dhan integration tests with a fake Dhan server (no network, no credentials)."""
import os

import pandas as pd
import pytest

from intraday import Backtester, Config
from intraday.data import synthetic_market, to_daily
from intraday.dhan import DhanClient, candles_to_frame, parse_scrip_master

BARS, NIFTY, META = synthetic_market(n_stocks=10, n_days=90, seed=5, start="2026-06-01")
IDS = {s: str(1000 + i) for i, s in enumerate(BARS)}
BY_ID = {v: k for k, v in IDS.items()}


def to_resp(df):
    utc = df.index.tz_localize("Asia/Kolkata").tz_convert("UTC")
    ts = ((utc - pd.Timestamp("1970-01-01", tz="UTC")) // pd.Timedelta("1s")).tolist()
    return {k: df[k].tolist() for k in ("open", "high", "low", "close", "volume")} | {"timestamp": ts}


class FakeDhan(DhanClient):
    def __init__(self, tmp):
        os.environ["DHAN_ACCESS_TOKEN"] = "test"
        super().__init__(cache_dir=str(tmp), min_interval=0, verbose=False)
        self._ids = IDS
        self.calls = []

    def _post(self, path, body, retries=0):
        self.calls.append((path, body))
        src = NIFTY if body["exchangeSegment"] == "IDX_I" else BARS[BY_ID[body["securityId"]]]
        f, t = pd.Timestamp(body["fromDate"]), pd.Timestamp(body["toDate"])
        if path == "/charts/historical":
            d = to_daily(src)
            return to_resp(d[(d.index >= f) & (d.index < t)])
        assert len(pd.bdate_range(f, t)) <= 90
        return to_resp(src[(src.index >= f) & (src.index <= t)])


def test_candles_to_frame_converts_epoch_to_ist():
    # 2026-06-01 09:15 IST = 03:45 UTC
    df = candles_to_frame({"open": [1], "high": [2], "low": [0.5], "close": [1.5], "volume": [10],
                           "timestamp": [pd.Timestamp("2026-06-01 03:45", tz="UTC").timestamp()]})
    assert df.index[0] == pd.Timestamp("2026-06-01 09:15")


def test_parse_scrip_master_both_layouts():
    compact = pd.DataFrame({"SEM_EXM_EXCH_ID": ["NSE", "NSE", "BSE"], "SEM_SEGMENT": ["E", "D", "E"],
                            "SEM_SMST_SECURITY_ID": ["2885", "999", "500325"],
                            "SEM_INSTRUMENT_NAME": ["EQUITY", "FUTSTK", "EQUITY"],
                            "SEM_TRADING_SYMBOL": ["RELIANCE", "RELIANCE-FUT", "RELIANCE"], "SEM_SERIES": ["EQ", "XX", "A"]})
    assert parse_scrip_master(compact).to_dict("records") == [{"symbol": "RELIANCE", "security_id": "2885"}]
    detailed = pd.DataFrame({"EXCH_ID": ["NSE"], "SEGMENT": ["E"], "SECURITY_ID": ["3045"], "INSTRUMENT": ["EQUITY"],
                             "UNDERLYING_SYMBOL": ["SBIN"], "SERIES": ["EQ"]})
    assert parse_scrip_master(detailed).iloc[0]["security_id"] == "3045"


def test_intraday_chunks_and_cache(tmp_path):
    c = FakeDhan(tmp_path)
    s = next(iter(BARS))
    df = c.intraday(s, "2026-06-01", "2026-10-02")
    assert len([x for x in c.calls if x[0] == "/charts/intraday"]) == 2          # 124 days -> 2 chunks
    assert (df.index == BARS[s].index).all() and (df.values == BARS[s].astype(float).values).all()
    c.calls.clear()
    c.load_intraday([s], "2026-06-01", "2026-08-31")
    n1 = len(c.calls)
    c.load_intraday([s], "2026-06-01", "2026-09-30")                             # only Sept is new
    assert len(c.calls) == n1 + 1 and c.calls[-1][1]["fromDate"].startswith("2026-09-01")


def test_backtest_on_dhan_data(tmp_path):
    c = FakeDhan(tmp_path)
    bars = c.load_intraday(list(BARS), "2026-06-01", "2026-10-02")
    daily = c.load_daily(list(bars), "2026-06-01", "2026-10-02")
    idx = c.intraday("NIFTY", "2026-06-01", "2026-10-02")
    res = Backtester(bars, Config(), daily=daily, meta=META, index_bars=idx).run(start="2026-07-15")
    assert len(res.days) > 30 and res.stats["trades"] >= 0


def test_live_mode_keeps_positions_open(tmp_path):
    c = FakeDhan(tmp_path)
    bars = c.load_intraday(list(BARS), "2026-06-01", "2026-10-02")
    days = sorted({d for b in bars.values() for d in b.index.normalize()})
    for day in days[40:]:                                     # find a day with a trade, cut it mid-trade
        full = Backtester(bars, Config(), meta=META).run(start=str(day.date()), end=str(day.date()))
        if full.trades.empty:
            continue
        t0 = pd.Timestamp(full.trades.iloc[0]["entry_time"])
        cut = {s: b[b.index <= t0] for s, b in bars.items()}
        live = Backtester(cut, Config(), meta=META).run(start=str(day.date()), end=str(day.date()), live=True)
        assert any(p.entry_time == t0 for p in live.open_positions)
        return
    pytest.skip("no trades in sample")
