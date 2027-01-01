# NSE ORB Autotrader

An opening-range breakout (ORB) strategy for NSE intraday stocks, written in Python.
It picks a watchlist before the open, trades 5-minute breakouts of the 9:15–9:30 range
with VWAP, EMA and volume filters, risks a fixed 1% per trade, and journals everything.

The same engine runs a **backtester** on historical data and a **paper trader** on live
[Dhan](https://dhanhq.co) candles, then emails a summary after the close. Two macOS
scheduled jobs make it hands-off.

> **Simulated fills only.** The code reads market data but has no order code: it never
> places, modifies or cancels a real order. Educational project, not investment advice.

## How it works

**A trading day, end to end**

![A trading day, from the 8:30 AM token refresh to the summary email](docs_images/1_trading_day_flow.png)

**One trade, from signal to exit**

![The life of one trade, from breakout candle to journal](docs_images/2_trade_lifecycle.png)

**The automation**

![Two scheduled jobs, two scripts, two outside services](docs_images/3_automation.png)

## Features

- Four selectable strategies on one engine, with a side-by-side comparison
- Pre-market scan: market bias, liquidity and volatility filters, catalyst scoring, top-5 watchlist, pivots and key levels
- Opening range with relative-volume filter, long and short breakout entries, skip rules
- Stop placement, 1% risk sizing, half off at 1.5R, stop to entry, 9 EMA trail, VWAP and 3:10 PM exits
- Daily limits: 2.5% loss, three losers, three trades
- Realistic costs: brokerage, STT, exchange fees, GST, stamp duty, slippage
- Backtests on Dhan (up to 5 years), Yahoo (about 60 days), your CSVs, or synthetic data
- Paper trading on live Dhan candles, with an HTML day-summary email
- Automatic Dhan token renewal and macOS scheduling
- Daily log in a Google Sheet: one row per date plus every trade ([setup](google_sheet/README.md))
- Runs on your Mac (launchd) or on Heroku (Scheduler + Postgres)
- 56 tests

**The daily summary email**

<img src="email_samples/day_summary.png" alt="Daily summary email with sample trades" width="480">

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python run_backtest.py --synthetic                # checks the code on random sample data
python run_backtest.py --yahoo                    # free: 40 large caps, last ~60 days of 5-min bars
python run_backtest.py --yahoo RELIANCE SBIN TCS  # your own list
python -m pytest -q tests                         # 56 tests (Dhan ones use a fake server)
```

Results land in `results/`: `trades.csv` (the journal), `days.csv` (bias,
watchlist, RVOL survivors, skips per day), `weekly.csv`, `equity.csv`, `summary.txt`.

### Choose a strategy

| Name | Idea | Stop | Exit |
|---|---|---|---|
| `orb` (default) | Close beyond the 9:15–9:30 range on 1.5× volume | Breakout candle or other side of the range | T1/T2, 9 EMA trail, VWAP, 3:10 PM |
| `vwap_pullback` | 6 closes on one side of VWAP, a dip to it, then a close back in the trend's direction | Beyond the last 3 candles | Same as `orb` |
| `prev_day_breakout` | First close beyond yesterday's high/low on 1.5× volume | Breakout candle | Same as `orb` |
| `vwap_reversion` | Neutral bias, price 2+ ATR from VWAP, then a candle closing beyond the previous one's high/low, from 10:00 | Beyond the last 3 candles | Close at or past VWAP, or 3:10 PM |

```bash
python run_backtest.py --list-strategies
python run_backtest.py --yahoo --strategy vwap_pullback
python run_backtest.py --yahoo --compare          # all of them on the same data
python paper_trade.py --strategy vwap_pullback    # or set STRATEGY=vwap_pullback in .env
```

Stock filters, watchlist, position size, costs and daily limits are the same for all.
`--compare` also shows the first 70% and last 30% of the days separately: a strategy that
does well in only one of them may just have been lucky. Paper trading runs one strategy at
a time; the journal, emails and Google Sheet keep each strategy's results apart.

**Add your own:** put a `Strategy` subclass in `intraday/strategies/` (copy
`prev_day_breakout.py`), return a `Signal` with a side and stop prices, and list it in
`ALL` in `intraday/strategies/__init__.py`. Its `settings` can change any `Config` field.

For a quick live look with the `orb` rules only:

```bash
python scan_today.py premarket --gift 0.6 --news TCS   # 8:30-9:15: watchlist + key levels
python scan_today.py live --gift 0.6                   # after 9:30, every 5 min: ORH/ORL, RVOL, signals
```

## Dhan (backtest and paper trading)

1. Copy `.env.example` to `.env` and fill in `DHAN_CLIENT_ID` and `DHAN_ACCESS_TOKEN`
   (web.dhan.co → My Profile → Access DhanHQ APIs). `.env` stays on your Mac; never share it.
   Historical and live candles need Dhan's **Data API plan** (about ₹499/month).
2. Backtest on up to 5 years of Dhan 5-minute candles (downloaded in 90-day chunks
   and cached in `data/cache/dhan`, so re-runs are fast):

```bash
python run_backtest.py --dhan --from 2025-12-01 --to 2026-11-27
python run_backtest.py --dhan RELIANCE SBIN TCS --from 2026-01-01
python run_backtest.py --dhan --universe data/universe.txt       # one NSE symbol per line
```

3. Paper trade during market hours. It runs the **same engine as the backtest** on
   Dhan's live 5-minute candles, prints the watchlist, opening ranges, signals and
   open positions every 5 minutes, and logs simulated trades. **No orders are sent.**

```bash
python paper_trade.py --gift 0.6        # start any time after 9:00; runs until about 3:15 PM
python paper_trade.py --date 2026-11-27 # replay a past day (try this on a weekend)
python paper_trade.py --date 2026-11-27 --to-journal   # replay and record it, e.g. a day the Mac was off
```

   Output goes to `paper/`: `journal.csv` (all paper trades, for the weekly review),
   `today.csv`, `events.log`. Replays write to `paper/replay/` and leave the journal and
   Google Sheet alone unless you add `--to-journal`.

### Email: daily summary

`paper_trade.py` emails one **day summary** after the 3:10 PM square-off: day P&L,
win rate, a table of the day's trades, the watchlist and bias, and running
expectancy across all paper trades. Add these to `.env` (Gmail needs an App
Password from myaccount.google.com/apppasswords):

```
SMTP_USER=you@gmail.com
SMTP_PASSWORD=your-16-letter-app-password
EMAIL_TO=you@gmail.com
```

Check the setup with `python paper_trade.py --test-email`. The summary is sent once
per day, even if you restart. A replay (`--date`) sends one for that day each time.
Per-trade emails are off by default; `--email exits` or `--email all` turns them on,
and `--email off` stops all email. A copy of each email is saved in `paper/emails/`.

### Run automatically every trading day (macOS)

```bash
bash install_schedule.sh          # every Mon-Fri at 9:05 AM; summary email after 3:10 PM
bash install_schedule.sh remove   # stop it
```

It uses `.venv` if present, logs each day to `paper/logs/`, and on market holidays
stops by 9:45 when no candles arrive. Bias comes from Nifty's opening gap, since
GIFT Nifty can't be read automatically. The Mac must be awake at 9:05 and stay awake
until about 3:20. The Dhan token is refreshed automatically (below).

### Run it on Heroku instead

Don't want to keep the Mac awake? [HEROKU.md](HEROKU.md) runs the same daily job on
Heroku Scheduler, keeping the token and journal in Heroku Postgres. One command sets it
up: `bash deploy_heroku.sh`.

### Dhan token: automatic refresh

Dhan tokens last 24 hours. `install_schedule.sh` also runs `refresh_token.py` every
day at 8:30 AM and 8:30 PM (and before each trading day), which swaps the token for a
new 24-hour one through Dhan's RenewToken API and saves it in `.env`. Paste a token
from Dhan Web once; after that it keeps itself alive as long as the Mac is on.

- If the Mac was off for over a day and the token lapsed, you get an email.
  Paste a new token into `.env` and run `python3 refresh_token.py --force`.
- Fully hands-off option: enable TOTP on your Dhan account and add `DHAN_PIN` and
  `DHAN_TOTP_SECRET` to `.env`. A lapsed token is then replaced by logging in with
  TOTP. This stores your login secrets on disk, so use it only on a Mac you alone use.
  `.env` is saved readable by your user only.

Security IDs come from Dhan's scrip master (downloaded once a day). If that download
fails, add `data/dhan_symbols.csv` with columns `symbol,security_id`.

## Where each step lives

| Step | What | Code |
|---|---|---|
| 1 | Market bias from GIFT Nifty (±0.5%) | `premarket.market_bias` |
| 2 | Ban list, ASM/GSM, 2%/5% bands | `premarket.passes_filters` + `data/meta.csv` |
| 3–4 | Liquidity and ATR% filters | `premarket.passes_filters` |
| 5–6 | Gap/news catalyst, score, top 5 | `premarket.score_candidate`, `build_watchlist` |
| 7 | PDH/PDL/PDC, pivot, R1/S1, swing S/R | `premarket.key_levels` |
| 8 | Opening range (9:15–9:30), RVOL ≥ 1.5 | `signals.opening_range`, `backtest` |
| 9–10 | Long/short breakout rules | `strategies/orb.py`, `signals.entry_signal` |
| 11 | Too extended / near circuit / event pending | `signals.skip_reason` |
| 12–14 | Stop, size, T1/T2 | `risk.choose_stop`, `position_size`, `targets` |
| 15–16 | Book half at T1, stop to entry, 9 EMA trail, VWAP exit, 3:10 PM square-off | `manager.Trade.on_bar` |
| 17 | 2.5% daily loss, 3 losers, 3 trades/day | `manager.DailyLimits` |
| 18 | Journal, win rate, R:R, expectancy, weekly review | `journal` |

Every threshold is in `intraday/config.py`. Change one with
`strategy_config("orb", min_rvol=2.0)` and re-run.

## Design choices

- **Bias in backtests**: historical GIFT Nifty isn't free, so the Nifty 50
  opening gap stands in. Supply your own with `--bias data/gift_nifty.csv`.
- **Pre-open price** = the 9:15 open. **Sector trend** = average gap of the
  sector's stocks in the universe.
- **News, events, ban/ASM lists** have no free historical feed. Supply them as
  CSVs (templates in `data/templates/`); without them, those rules are inactive.
- **"Too late" (Step 11)** uses ATR(14) on 5-min bars. 1.5 × the *daily* ATR
  almost never triggers. Switch with `extension_atr_source="daily"`.
- **"Sensible" stop**: the tighter stop is used unless it's under 0.25% from
  entry. Trades needing a stop over 2.5% are skipped.
- **Fills**: signal on a 5-min close, fill at the next bar's open, with 0.02%
  slippage per side and approximate Zerodha-style charges (brokerage, STT,
  exchange, GST, stamp). If a stop and a target fall in the same bar, the stop
  is assumed to come first.
- **Daily loss cap** counts open risk and the new trade's own risk, so a new trade is
  skipped if everything stopping out would pass the cap (before charges and gaps).

## Getting 6–12 months of data

Yahoo gives only ~60 days of 5-min bars. For a proper backtest, export history
from your broker's historical API (Kite Connect, Upstox, Dhan, Angel) into
`data/bars.csv` (format in `data/templates/bars.csv`, or a folder of
`<SYMBOL>.csv`) and run:

```bash
python run_backtest.py --csv data/bars.csv --meta data/meta.csv --news data/news.csv \
       --events data/events.csv --bias data/gift_nifty.csv
```

## Disclaimer

This is an educational project. The thresholds are common starting points, not proven
values: backtest them on 6–12 months of data, paper trade for 1–2 months, and start small.
Automating real orders through a broker API in India falls under SEBI's framework for
retail algorithmic trading, so check your broker's requirements first.
