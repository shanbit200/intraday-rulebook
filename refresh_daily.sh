#!/bin/bash
# Started by launchd at 8:30 AM and 8:30 PM (see install_schedule.sh).
# Runs through /bin/bash, like run_daily.sh, so the Full Disk Access you gave
# /bin/bash also covers this job (the project is inside ~/Documents).
cd "$(dirname "$0")" || exit 1
mkdir -p paper
if [ -x .venv/bin/python ]; then PY=.venv/bin/python; else PY=$(command -v python3); fi
echo "$(date '+%Y-%m-%d %H:%M') $("$PY" refresh_token.py 2>&1 | tail -1)" >> paper/token.log
