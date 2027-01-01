#!/bin/bash
# One-time Heroku setup and deploy. Run from the project folder on your Mac:
#   bash deploy_heroku.sh                 # app name defaults to intraday-rulebook-paper
#   bash deploy_heroku.sh my-app-name
# Re-run any time to deploy new commits; steps already done are skipped.
# See HEROKU.md for what this does and what it costs.
set -e
cd "$(dirname "$0")"
APP="${1:-intraday-rulebook-paper}"

command -v heroku >/dev/null || { echo "Install the Heroku CLI first: brew install heroku/brew/heroku"; exit 1; }
heroku auth:whoami >/dev/null 2>&1 || heroku login
[ -f .env ] || { echo "No .env here. Run this from the project folder."; exit 1; }
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "You have uncommitted changes. Heroku deploys only committed code, so commit first:"
  echo "  git add -A && git commit -m 'Heroku support'"; exit 1
fi

echo "== App"
heroku apps:info -a "$APP" >/dev/null 2>&1 || heroku create "$APP"
heroku git:remote -a "$APP" >/dev/null

echo "== Database (keeps the token and journal)"
NEON="$(grep '^NEON_DATABASE_URL=' .env | head -1 | cut -d= -f2- | tr -d "\"'" || true)"
CURRENT="$(heroku config:get DATABASE_URL -a "$APP")"
if [ -n "$CURRENT" ]; then
  if [ -n "$NEON" ] && [ "$CURRENT" != "$NEON" ]; then
    echo "Still using the existing database. To move it to Neon: .venv/bin/python migrate_to_neon.py --app $APP --switch"
  else
    echo "already set up"
  fi
elif [ -n "$NEON" ]; then
  heroku config:set -a "$APP" "DATABASE_URL=$NEON" >/dev/null
  echo "using Neon"
else
  heroku addons:create heroku-postgresql:essential-0 -a "$APP" --wait
fi

echo "== Scheduler (starts the daily run)"
heroku addons -a "$APP" | grep -q scheduler || heroku addons:create scheduler:standard -a "$APP"

echo "== Settings from .env (values are not printed)"
args=(TZ=Asia/Kolkata)
while IFS= read -r line || [ -n "$line" ]; do
  case "$line" in ''|\#*) continue;; esac
  k="${line%%=*}"; v="${line#*=}"; v="${v%\"}"; v="${v#\"}"
  case "$k" in DHAN_TOKEN_ISSUED|DATABASE_URL|NEON_DATABASE_URL) continue;; esac
  [ -n "$v" ] && args+=("$k=$v")
done < .env
heroku config:set -a "$APP" "${args[@]}" >/dev/null
echo "set: $(printf '%s ' "${args[@]%%=*}")"

echo "== Deploy"
git push heroku HEAD:main

echo "== Hand the Dhan token over to Heroku"
# Renewing gives a new token and cancels the old one, so only one place may renew it.
heroku run -a "$APP" --exit-code -- python refresh_token.py --force
if launchctl list 2>/dev/null | grep -q com.intraday; then
  bash install_schedule.sh remove
  echo "Turned off the Mac schedules: Heroku renews the token now, and two renewers would cancel each other."
fi

echo "== Last step, in the browser"
echo "Add two jobs in Heroku Scheduler (the page opens now). Times are UTC."
echo "  1. Every day at 3:30 AM UTC (9:00 AM IST):  bash heroku_daily.sh"
echo "  2. Every day at 3:00 PM UTC (8:30 PM IST):  python refresh_token.py"
heroku addons:open scheduler -a "$APP" || true
echo "Done. Test any time with:  heroku run -a $APP -- python paper_trade.py --date 2026-11-27"
