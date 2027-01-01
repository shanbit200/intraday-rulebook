# Daily paper-trading log in Google Sheets

After each trading day, `paper_trade.py` writes one row per date to a Google Sheet,
plus that day's trades. It uses a small Apps Script inside your sheet, so there are no
Google Cloud projects, API keys or service accounts to set up. About 5 minutes, once.

## 1. Make the sheet and paste the script

1. Create a new Google Sheet, e.g. "Paper trading log".
2. **Extensions → Apps Script**. Delete what's there, paste all of `Code.gs` from this
   folder, and save.
3. In the Apps Script editor: **Project Settings (gear) → Script properties → Add
   property**. Name `SECRET`, value: any long random text (for example the output of
   `python3 -c "import secrets; print(secrets.token_urlsafe(24))"`).

## 2. Deploy it as a web app

1. **Deploy → New deployment → gear → Web app**.
2. Execute as: **Me**. Who has access: **Anyone**. ("Anyone" lets your Mac or Heroku
   post without a Google login; the SECRET stops anyone else writing to it.)
3. **Deploy**, allow the permissions it asks for (Google shows an "unverified app"
   warning for your own script: Advanced → Go to project), and copy the **Web app URL**
   ending in `/exec`.

## 3. Tell the code where it is

Add to `.env` on your Mac:

```
GSHEET_URL=https://script.google.com/macros/s/XXXXXXXX/exec
GSHEET_SECRET=the same text as the SECRET property
```

On Heroku instead: `heroku config:set -a intraday-rulebook-paper GSHEET_URL=... GSHEET_SECRET=...`

## 4. Check it, and fill in past days

```bash
python3 sync_sheet.py --test     # adds a 2000-01-03 test row; delete it afterwards
python3 sync_sheet.py            # backfills every day already in the paper journal
```

From then on every run updates the sheet automatically, including holidays
("No data") and days with no setups ("No trades").

## What you get

**Daily** tab, one row per date, green for a profit day and red for a loss day:
Date, Status, Bias, Watchlist, Trades, Wins, Losses, Gross ₹, Costs ₹, Net ₹, Total R,
Open at end, Daily limit hit, All trades so far, Net ₹ so far, Win rate % so far,
Expectancy ₹/trade, Note (skip reasons), Updated, Strategy. The "so far" columns count that
strategy only, and a date has one row per strategy you ran.

**Trades** tab: every paper trade with entry, stop, quantity, exit, exit reason, T1 hit,
costs, net P&L and R.

Re-sending a date replaces its rows, so re-runs never duplicate anything. Replays (`--date`)
don't touch the sheet unless you add `--to-journal`. The backfill keeps the bias, watchlist,
status and note a row already has; this needs the current `Code.gs`, as does
keeping strategies apart, so if you set the sheet up earlier, paste it in again and deploy a new version.
If you change `Code.gs` later, use **Deploy → Manage deployments → edit → New version**
so the URL stays the same.
