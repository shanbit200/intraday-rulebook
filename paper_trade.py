"""Paper trading on live Dhan candles. Simulated fills only. No orders are ever sent.

Every 5 minutes (just after each candle closes) it pulls the day's 5-minute
candles from Dhan and replays them through exactly the same engine as the
backtest, so paper results and backtest results follow the same rules.

  python paper_trade.py                         # run through the trading day (start any time after 9:00)
  python paper_trade.py --gift 0.6              # GIFT Nifty % change sets the bias (else Nifty's opening gap)
  python paper_trade.py --strategy vwap_pullback   # default: STRATEGY in .env, else orb; see --list-strategies
  python paper_trade.py --once                  # one update and exit
  python paper_trade.py --date 2026-11-27       # replay a past day as if live (handy on weekends)
  python paper_trade.py --date 2026-11-27 --to-journal   # also record it, e.g. a day the Mac was off

Files written to paper/:
  journal.csv     every closed paper trade (kept across days)
  today.csv       today's trades and open positions
  events.log      entries and exits as they happen
  emails/         a copy of every email (HTML), sent or not
  replay/         today.csv and events.log of replays (--date), kept apart from live results

Email (set SMTP_* and EMAIL_TO in .env, see .env.example):
  --email summary   one day-summary email after the 3:10 PM square-off (default)
  --email exits     also an exit result for each trade
  --email all       also an entry alert for each trade
  --email off
  python paper_trade.py --test-email   # send a sample summary email and exit
"""
import argparse
import os
import time as _time
from datetime import datetime, timedelta

import pandas as pd

from intraday import Backtester
from intraday.data import load_meta
from intraday.dhan import DhanClient, DhanError, load_env
from intraday.journal import COLUMNS, summary_stats
from intraday.notify import Mailer, entry_email, exit_email, summary_email
from intraday import gsheet, store
from intraday.strategies import DEFAULT, STRATEGIES, ListStrategies, strategy_config
from run_backtest import NIFTY_200_SAMPLE, load_universe

OUT = "paper"


def ist_now() -> pd.Timestamp:
    return pd.Timestamp.now(tz="Asia/Kolkata").tz_localize(None)


def merge_bars(old, new):
    """Add newly fetched candles to the ones we have. A failed download returns only cached
    past days, so replacing instead of merging would lose today's candles."""
    if old is None or old.empty:
        return new
    df = pd.concat([old, new])
    return df[~df.index.duplicated(keep="last")].sort_index()


def closed_only(bars, now):
    return {s: df[df.index + timedelta(minutes=5) <= now] for s, df in bars.items()}


def fmt_trade(t) -> str:
    goal = "target VWAP" if t.target_vwap else f"T1 {t.t1:.2f}{' (hit)' if t.t1_hit else ''}  T2 {t.t2:.2f}"
    return (f"{t.symbol} {t.side} {t.qty} @ {t.entry:.2f}  stop {t.stop:.2f}  {goal}  left {t.remaining}")


def cycle(client, universe, watch, daily, meta, cfg, day, now, gift, seen, refresh_all, notifier=None,
          record=True, out=OUT):
    start = day - timedelta(days=45)                  # history for EMAs, avg volume and RVOL
    syms = universe if refresh_all or not watch else watch
    fresh = client.load_intraday(syms, start, day)
    if refresh_all:
        # only the watchlist is fetched after this, so give failed symbols a second chance now
        missing = [s for s in syms if s not in fresh or fresh[s].empty or fresh[s].index[-1] < day]
        if len(missing) < len(syms):                  # all missing = holiday, nothing to retry
            fresh.update(client.load_intraday(missing, start, day) if missing else {})
    for s, df in fresh.items():
        cycle.bars[s] = merge_bars(cycle.bars.get(s), df)
    bars = closed_only(cycle.bars, now)
    # The whole day is replayed every cycle, so its bias must not change once set.
    idx, chg = None, gift if gift is not None else cycle.bias.get(day.date())
    if chg is None:
        try:
            idx = client.intraday("NIFTY", day - timedelta(days=7), day)
            idx = idx[idx.index + timedelta(minutes=5) <= now]
        except DhanError as e:
            print(f"  NIFTY index: {e} (falling back to the universe's median gap)")
    bias_series = {day.date(): chg} if chg is not None else None
    bt = Backtester(bars, cfg, daily=daily, meta=meta, index_bars=idx, bias_series=bias_series)
    res = bt.run(start=str(day.date()), end=str(day.date()), live=True)
    ld = res.last_day
    if not ld or ld["date"] != day.date():
        print(f"[{now:%H:%M}] no data for {day.date()} yet")
        return [], None
    if gift is None:
        cycle.bias.setdefault(day.date(), ld["bias_change_pct"])

    # ---- print status ----
    print(f"\n[{now:%H:%M}] bias {ld['bias']} ({ld['bias_change_pct']:+.2f}%)" if ld["bias_change_pct"] == ld["bias_change_pct"]
          else f"\n[{now:%H:%M}] bias {ld['bias']}")
    print("  watchlist: " + (", ".join(f"{c.symbol}({c.score}: {', '.join(c.reasons)})" for c in ld["watchlist"]) or "none"))
    if ld["active"]:
        print("  trading:   " + ", ".join(f"{s} ORH {o.high:.2f} ORL {o.low:.2f} RVOL {o.rvol:.1f}" for s, o in ld["active"].items()))
    elif now.time() >= cfg.entry_start:
        print("  trading:   none passed RVOL >= %.1f" % cfg.min_rvol)
    for s, p in ld.get("pending", {}).items():
        print(f"  signal:    {p['side']} {s} on the {p['time']:%H:%M} candle, fills at next open")
    for t in res.open_positions:
        print("  open:      " + fmt_trade(t))
    if ld["skips"]:
        print("  skipped:   " + "; ".join(f"{k}: {v}" for k, v in ld["skips"].items()))
    if ld["halted"]:
        print("  DAILY LIMIT HIT: no new trades today")

    # ---- events and files ----
    os.makedirs(out, exist_ok=True)
    events = []
    for t in res.open_positions:
        key = ("open", t.symbol, t.entry_time)
        if key not in seen:
            events.append(f"{t.entry_time:%Y-%m-%d %H:%M} ENTRY {fmt_trade(t)}")
            seen.add(key)
    closed = res.trades
    for _, r in closed.iterrows():
        key = ("closed", r["symbol"], pd.Timestamp(r["entry_time"]))
        if key not in seen:
            if ("open", r["symbol"], pd.Timestamp(r["entry_time"])) not in seen:
                events.append(f"{pd.Timestamp(r['entry_time']):%Y-%m-%d %H:%M} ENTRY {r['symbol']} {r['side']} {r['qty']} @ {r['entry']}")
            events.append(f"{pd.Timestamp(r['exit_time']):%Y-%m-%d %H:%M} EXIT  {r['symbol']} {r['exit_reason']} avg {r['avg_exit']} "
                          f"net Rs {r['net_pnl']:+.0f} ({r['r_multiple']:+.2f}R)")
            seen.add(key)
            seen.add(("open", r["symbol"], pd.Timestamp(r["entry_time"])))
    if events:
        with open(os.path.join(out, "events.log"), "a") as f:
            f.write("\n".join(events) + "\n")
        print("\n".join("  >>> " + e for e in events))

    open_rows = pd.DataFrame([{"symbol": t.symbol, "side": t.side, "entry_time": t.entry_time, "entry": round(t.entry, 2),
                               "initial_stop": round(t.initial_stop, 2), "qty": t.qty, "exit_reason": "OPEN",
                               "notes": f"stop {t.stop:.2f} remaining {t.remaining}"} for t in res.open_positions])
    pd.concat([closed, open_rows]).to_csv(os.path.join(out, "today.csv"), index=False)
    if record and not closed.empty:
        j = store.read_journal()
        j = pd.concat([j if j is not None else pd.DataFrame(columns=COLUMNS), closed])
        j["entry_time"] = pd.to_datetime(j["entry_time"]).astype(str)
        store.write_journal(j.drop_duplicates(["setup", "symbol", "entry_time"], keep="last").sort_values("entry_time", kind="stable"))
    print(f"  day P&L so far: Rs {closed['net_pnl'].sum() if not closed.empty else 0:+.0f} "
          f"({len(closed)} closed, {len(res.open_positions)} open)")
    if notifier:
        notifier.on_cycle(res, cfg)
    return [c.symbol for c in ld["watchlist"]], res


cycle.bars = {}
cycle.bias = {}          # date -> index % change, fixed at the first cycle that has data


class Notifier:
    """Sends each email once, remembering what was sent (paper/emailed.txt, or Postgres on Heroku)."""

    def __init__(self, mode: str, capital: float, strategy: str = DEFAULT):
        self.mode, self.capital, self.strategy = mode, capital, strategy
        self.mailer = Mailer(preview_dir=os.path.join(OUT, "emails"))
        self.sent = store.read_emailed()

    def _once(self, key, build):
        if key in self.sent:
            return
        if self._send(build()):
            self._mark(key)

    def _send(self, email) -> bool:
        """True when there is nothing more to do: it was sent, or email isn't set up."""
        return self.mailer.send(*email) or not self.mailer.configured

    def _mark(self, key):
        self.sent.add(key)
        store.add_emailed(key)

    def on_cycle(self, res, cfg):
        if self.mode in ("off", "summary"):
            return
        bias = res.last_day.get("bias", "")
        if self.mode == "all":
            for t in res.open_positions:
                self._once(f"entry|{t.symbol}|{t.entry_time}|{t.setup}", lambda t=t: entry_email(t, bias, self.capital))
        rows = res.trades.to_dict("records")
        running = 0.0
        for i, (t, row) in enumerate(zip(res.closed_trades, rows), 1):
            running += row["net_pnl"]
            self._once(f"exit|{t.symbol}|{t.entry_time}|{t.setup}",
                       lambda t=t, row=row, running=running, i=i: exit_email(t, row, running, i, self.capital))

    def summary(self, res, day, once_per_day=True):
        """Day summary. Live runs send it once per date; replays send it every time."""
        if self.mode == "off" or res is None or not res.last_day:
            return
        key = f"summary|{pd.Timestamp(day).date()}|{self.strategy}"
        if once_per_day and key in self.sent:
            return
        jdf = store.read_journal(self.strategy)
        js = summary_stats(jdf, self.capital) if jdf is not None else {}
        ld = res.last_day
        email = summary_email(day, ld["bias"], ld["watchlist"], res.trades, res.open_positions,
                              ld["halted"], js, self.capital, self.strategy)
        for wait in (60, 60, 0):                      # the run ends after this, so retry now
            if self._send(email):
                if once_per_day:
                    self._mark(key)
                return
            _time.sleep(wait)
        print("  The day summary could not be emailed. Run paper_trade.py again today to retry.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gift", type=float, help="GIFT Nifty %% change vs Nifty's previous close")
    ap.add_argument("--universe", help="text file of NSE symbols, one per line (default: 40-stock sample)")
    ap.add_argument("--meta", help="CSV symbol,sector,in_ban_list,in_asm_gsm,circuit_band_pct")
    ap.add_argument("--capital", type=float, default=100_000)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--date", help="replay a past day, YYYY-MM-DD")
    ap.add_argument("--to-journal", action="store_true",
                    help="with --date: add the replayed trades to the paper journal and Google Sheet")
    ap.add_argument("--email", choices=["all", "exits", "summary", "off"], default="summary")
    ap.add_argument("--strategy", choices=list(STRATEGIES), help="default: STRATEGY in .env, else orb")
    ap.add_argument("--list-strategies", action=ListStrategies)
    ap.add_argument("--test-email", action="store_true", help="send sample emails and exit")
    a = ap.parse_args()
    if a.to_journal and not a.date:
        ap.error("--to-journal needs --date")

    load_env()
    strategy = a.strategy or os.environ.get("STRATEGY") or DEFAULT
    if strategy not in STRATEGIES:
        ap.error(f"STRATEGY={strategy} in .env is not one of: {', '.join(STRATEGIES)}")
    cfg = strategy_config(strategy, capital=a.capital)
    if a.test_email:
        send_samples(cfg, a.email)
        return
    notifier = Notifier(a.email, cfg.capital, cfg.strategy)
    if a.email != "off" and not notifier.mailer.configured:
        print("Email is not set up (SMTP_USER, SMTP_PASSWORD, EMAIL_TO in .env); emails will be saved to paper/emails/.")
    client = DhanClient()
    universe = load_universe(a.universe) if a.universe else NIFTY_200_SAMPLE
    meta = load_meta(a.meta)
    replay = a.date is not None
    day = pd.Timestamp(a.date) if replay else ist_now().normalize()
    if day.weekday() >= 5:
        print(f"{day.date()} is a weekend. Use --date with a recent weekday to replay it.")
        return

    print(f"Paper trading {day.date()} with {cfg.strategy} on {len(universe)} symbols, capital Rs {cfg.capital:,.0f}. "
          "Simulated fills only; no orders are sent.")
    print("Loading daily history for the filters ...")
    daily = client.load_daily(universe, day - timedelta(days=200), day - timedelta(days=1))
    seen, watch = set(), []
    # The square-off fills on the 3:10 candle, which is complete only at 3:15.
    end_at = day + timedelta(hours=cfg.square_off.hour, minutes=cfg.square_off.minute + cfg.bar_minutes)
    give_up_at = end_at + timedelta(minutes=15)       # if that candle is late or a download fails

    if replay:
        now = day + timedelta(hours=15, minutes=30)
        _, res = cycle(client, universe, watch, daily, meta, cfg, day, now, a.gift, seen, refresh_all=True, notifier=notifier,
                       record=a.to_journal, out=os.path.join(OUT, "replay"))
        if not a.to_journal:
            print("  Replay only: the paper journal and Google Sheet are unchanged (add --to-journal to record it).")
    else:
        first, res = True, None
        while True:
            now = ist_now()
            if now.time() < cfg.entry_start:
                nxt = day + timedelta(hours=cfg.entry_start.hour, minutes=cfg.entry_start.minute, seconds=20)
                print(f"Waiting for the opening range to finish (until {nxt:%H:%M:%S}) ...")
                _time.sleep(max(5, (nxt - now).total_seconds()))
                continue
            w, r = cycle(client, universe, watch, daily, meta, cfg, day, now, a.gift, seen, refresh_all=first, notifier=notifier)
            watch, res = (w or watch), (r or res)
            first = False
            if res is None and now.time() >= datetime.strptime("09:45", "%H:%M").time():
                print(f"No candles for {day.date()} by 9:45. Treating it as a market holiday and stopping.")
                gsheet.push(gsheet.day_payload(day, "No data (holiday or Dhan problem)", journal=store.read_journal(cfg.strategy),
                                               capital=cfg.capital, note="no candles by 9:45", strategy=cfg.strategy))
                return
            still_open = res is not None and bool(res.open_positions)
            if a.once or now >= give_up_at or (now >= end_at and not still_open):
                break
            nxt = now.floor("5min") + timedelta(minutes=5, seconds=20)   # 20 s after the next candle closes
            _time.sleep(max(5, (nxt - ist_now()).total_seconds()))

    day_over = replay or ist_now() >= end_at
    if replay:
        notifier.summary(res, day, once_per_day=False)
    elif day_over:                                    # the trading day is over
        notifier.summary(res, day)
    else:
        print("Stopped before 3:15 PM, so no day summary was emailed. Run again after the close to send it.")
    if not replay or a.to_journal:
        sheet_day(res, day, cfg, day_over)
    jdf = store.read_journal(cfg.strategy)
    if jdf is not None:
        s = summary_stats(jdf, cfg.capital)
        print(f"\nPaper journal so far ({cfg.strategy}): {s.get('trades', 0)} trades, win rate {s.get('win_rate_pct')}%, "
              f"expectancy Rs {s.get('expectancy_rs')} per trade, net Rs {s.get('total_net_pnl')}")


def sheet_day(res, day, cfg, day_over: bool):
    """One row per date in the Google Sheet (if GSHEET_URL is set)."""
    if not gsheet.configured():
        return
    if res is None or not res.last_day:
        gsheet.push(gsheet.day_payload(day, "No data", journal=store.read_journal(cfg.strategy), capital=cfg.capital,
                                       strategy=cfg.strategy))
        return
    ld = res.last_day
    j = store.read_journal(cfg.strategy)
    if j is not None:                                 # running totals as of that day
        j = j[pd.to_datetime(j["entry_time"]) < pd.Timestamp(day) + timedelta(days=1)]
    status = ("Stopped early" if not day_over else "Daily limit hit" if ld["halted"]
              else "Traded" if not res.trades.empty else "No trades")
    skips = "; ".join(f"{k}: {v}" for k, v in (ld.get("skips") or {}).items())
    gsheet.push(gsheet.day_payload(day, status, ld["bias"], ld["watchlist"], res.trades, res.open_positions,
                                   ld["halted"], j, cfg.capital, note=skips[:300], strategy=cfg.strategy))


def send_samples(cfg, mode="summary"):
    """Build sample emails from made-up trades so you can check the look and the SMTP settings."""
    from intraday.manager import Fill, Trade
    from intraday.premarket import Candidate
    t0 = pd.Timestamp("2026-11-27 10:05")
    win = Trade("RELIANCE", "BUY", t0, entry=1482.40, stop=1474.90, qty=133, t1=1493.65, t2=1501.15, score=4,
                notes="ORH 1480.10 ORL 1471.20 RVOL 2.1")
    win.fills = [Fill(t0 + timedelta(minutes=35), 67, 1493.65, "T1"), Fill(t0 + timedelta(minutes=80), 66, 1499.10, "trail")]
    win.remaining, win.t1_hit = 0, True
    loss = Trade("TATASTEEL", "SELL", t0 + timedelta(minutes=40), entry=152.35, stop=153.10, qty=1333, t1=151.22, t2=150.48,
                 score=3, notes="ORH 153.40 ORL 152.60 RVOL 1.8")
    loss.fills, loss.remaining = [Fill(t0 + timedelta(minutes=60), 1333, 153.12, "stop")], 0
    from intraday.journal import Journal
    j = Journal(cfg)
    j.log(win); j.log(loss)
    df = j.to_frame()
    m = Mailer(preview_dir=os.path.join(OUT, "emails"))
    if not m.configured:
        print("SMTP not configured, so the samples are only saved to paper/emails/.")
    if mode == "all":
        m.send(*entry_email(win, "BULLISH", cfg.capital))
    if mode in ("all", "exits"):
        m.send(*exit_email(win, df.iloc[0].to_dict(), df.iloc[0]["net_pnl"], 1, cfg.capital))
    wl = [Candidate("RELIANCE", 1480, 1465, 1478, 1460, 5e6, 7e9, 30, score=4),
          Candidate("TATASTEEL", 152, 154, 155, 151, 3e7, 4e9, 3.5, score=3)]
    m.send(*summary_email(t0.normalize(), "BULLISH", wl, df, [], False, summary_stats(df, cfg.capital), cfg.capital))


if __name__ == "__main__":
    main()
