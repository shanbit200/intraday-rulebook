# Running on Heroku

Runs the daily paper trader on Heroku instead of your Mac, so it doesn't matter
whether the Mac is awake. Still simulated fills only: no orders are ever sent.

## What runs

| Heroku Scheduler job (UTC) | IST | Command | Does |
|---|---|---|---|
| Daily 3:30 AM | 9:00 AM | `bash heroku_daily.sh` | renews the Dhan token, paper trades until 3:10 PM, emails the day summary |
| Daily 3:00 PM | 8:30 PM | `python refresh_token.py` | renews the token again so it never reaches 24 hours |

On weekends the morning job only renews the token. On market holidays it stops by 9:45.

Heroku's disk is wiped at least once a day, so the things that must last live in
a Postgres database, Heroku's own or [Neon](#use-neon-instead-of-heroku-postgres) (one table, `kv`): the current Dhan token, the paper-trade journal
(for the running expectancy in the summary), and which emails were already sent.
The code uses Postgres only when `DATABASE_URL` is set, so the Mac setup keeps working.

## Set up (once)

1. Create a Heroku account and add a payment method (heroku.com).
2. Install the CLI: `brew install heroku/brew/heroku`
3. Commit, then run the setup script from the project folder:

```bash
git add -A && git commit -m "Heroku support"
bash deploy_heroku.sh                 # or: bash deploy_heroku.sh your-app-name
```

It creates the app, adds Postgres (`essential-0`, unless you use Neon) and Scheduler, copies your `.env`
values into Heroku config vars (plus `TZ=Asia/Kolkata`), deploys, moves the Dhan token
over to Heroku, and turns off the Mac's launchd jobs. Only one place may renew the
token: each renewal cancels the previous token.

4. In the Scheduler page it opens, add the two jobs from the table above.
   Pick the smallest dyno size offered (Eco or Basic).

## Use Neon instead of Heroku Postgres

[Neon](https://neon.tech) is a separate Postgres service; this app's data is tiny, so it
should fit their free plan (check their current limits). Heroku still runs the app.

Create a Neon project, copy its **direct** connection string (turn connection pooling
off), and put it in `.env` on your Mac. It contains a password, so never share it:

```
NEON_DATABASE_URL=postgresql://user:password@ep-....neon.tech/neondb?sslmode=require
```

**New setup:** that's all. `bash deploy_heroku.sh` uses Neon and adds no Heroku Postgres.

**Moving an existing app:** do it when nothing is running: not 9:00 AM-3:30 PM on a
trading day, and not around 8:30 PM, when the token is renewed.

```bash
bash deploy_heroku.sh                    # first: the code that copes with Neon pausing
.venv/bin/python migrate_to_neon.py               # copy and check; Heroku keeps using its own database
.venv/bin/python migrate_to_neon.py --switch      # copy again, check, then point Heroku at Neon
heroku run -a intraday-rulebook-paper -- python refresh_token.py    # should say "no refresh needed"
```

Add `--app your-app-name` if you changed the name. The old database stays attached as
`OLD_HEROKU_DB`, and keeps costing money until you delete it. After a full trading day on
Neon, take a backup and delete it (this can't be undone):

```bash
heroku pg:backups:capture OLD_HEROKU_DB -a intraday-rulebook-paper
heroku pg:backups:download -a intraday-rulebook-paper
heroku addons:destroy OLD_HEROKU_DB -a intraday-rulebook-paper
```

**To go back** before deleting it (trades and token renewals since the switch stay in Neon,
so you may need to paste a new Dhan token):

```bash
heroku config:unset DATABASE_URL -a intraday-rulebook-paper
heroku addons:attach intraday-rulebook-paper::OLD_HEROKU_DB --as DATABASE -a intraday-rulebook-paper
```

## Cost

Postgres `essential-0` plus a small dyno for about 6.5 hours a day. At Heroku's list
prices that is roughly USD 10 a month; check heroku.com/pricing before you start.
Scheduler itself is free. With Neon you pay Heroku only for the dyno.

## Day to day

```bash
heroku logs -a intraday-rulebook-paper --tail                      # watch today's run
heroku run -a intraday-rulebook-paper -- python paper_trade.py --date 2026-11-27   # replay a day
git push heroku main                                                # deploy new code
heroku pg:psql -a intraday-rulebook-paper -c "select value from kv where key='journal_csv'"
```

(`heroku pg:psql` is for Heroku Postgres. On Neon, run the query in their SQL editor.)

**If the token lapses** (you get the "Dhan token needs attention" email):

```bash
heroku config:set -a intraday-rulebook-paper DHAN_ACCESS_TOKEN=<new token from web.dhan.co>
heroku run -a intraday-rulebook-paper -- python refresh_token.py --force
```

**Back to the Mac:** remove the two Scheduler jobs, paste a fresh token into `.env`,
and run `bash install_schedule.sh`.

Heroku's outbound IP addresses change. That's fine for Dhan's data APIs. If this ever
places real orders, brokers in India require a registered static IP, which needs a
static-IP add-on.
