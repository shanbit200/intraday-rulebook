#!/bin/bash
# Started by launchd every weekday morning (see install_schedule.sh).
# Runs the paper trader for the day; it emails the day summary after 3:10 PM.
cd "$(dirname "$0")" || exit 1
export PYTHONUNBUFFERED=1
mkdir -p paper/logs
LOG="paper/logs/$(date +%Y-%m-%d).log"
{
  echo "=== $(date) starting paper trading ==="
  if [ -x .venv/bin/python ]; then PY=.venv/bin/python; else PY=$(command -v python3); fi
  "$PY" refresh_token.py || echo "token refresh failed; trying with the current token"
  # -u writes the log as it goes; caffeinate -i stops the Mac idling to sleep until the run ends
  /usr/bin/caffeinate -i "$PY" -u paper_trade.py $PAPER_ARGS
  code=$?
  echo "=== $(date) finished (exit $code) ==="
} >> "$LOG" 2>&1
exit $code
