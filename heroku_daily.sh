#!/bin/bash
# Heroku Scheduler runs this every day at 03:30 UTC (9:00 AM IST). See HEROKU.md.
# Renews the Dhan token, then paper trades until 3:10 PM and emails the day summary.
# On weekends paper_trade.py exits at once, but the token still gets renewed.
export PYTHONUNBUFFERED=1
python refresh_token.py || echo "token refresh failed; trying with the current token"
python paper_trade.py $PAPER_ARGS
