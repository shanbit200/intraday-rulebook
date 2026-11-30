#!/bin/bash
# Schedules paper trading for every weekday at 9:05 AM (Mac local time, set it to IST).
#   ./install_schedule.sh            install or update
#   ./install_schedule.sh remove     uninstall
#   PAPER_ARGS="--gift 0.6" ./install_schedule.sh   pass extra options to paper_trade.py
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
LABEL="com.intraday.papertrade"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
TLABEL="com.intraday.dhantoken"
TPLIST="$HOME/Library/LaunchAgents/$TLABEL.plist"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootout "gui/$(id -u)/$TLABEL" 2>/dev/null || true
if [ "$1" = "remove" ]; then
  rm -f "$PLIST" "$TPLIST"; echo "Removed the paper-trading and token-refresh schedules."; exit 0
fi

chmod +x "$DIR/run_daily.sh" "$DIR/refresh_daily.sh"
mkdir -p "$HOME/Library/LaunchAgents"
DAYS=""
for d in 1 2 3 4 5; do
  DAYS="$DAYS<dict><key>Weekday</key><integer>$d</integer><key>Hour</key><integer>9</integer><key>Minute</key><integer>5</integer></dict>"
done
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>$DIR/run_daily.sh</string></array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>EnvironmentVariables</key><dict>
    <key>PAPER_ARGS</key><string>${PAPER_ARGS:-}</string>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
  </dict>
  <key>StartCalendarInterval</key><array>$DAYS</array>
  <key>StandardOutPath</key><string>$DIR/paper/launchd.out</string>
  <key>StandardErrorPath</key><string>$DIR/paper/launchd.err</string>
</dict></plist>
PL
# Token refresh: every day (weekends too) at 8:30 AM and 8:30 PM, so the 24-hour token never lapses
cat > "$TPLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$TLABEL</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>$DIR/refresh_daily.sh</string></array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
  </dict>
  <key>StartCalendarInterval</key><array>
    <dict><key>Hour</key><integer>8</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Hour</key><integer>20</integer><key>Minute</key><integer>30</integer></dict>
  </array>
  <key>StandardOutPath</key><string>$DIR/paper/launchd.out</string>
  <key>StandardErrorPath</key><string>$DIR/paper/launchd.err</string>
</dict></plist>
PL
mkdir -p "$DIR/paper"
launchctl bootstrap "gui/$(id -u)" "$PLIST"
launchctl bootstrap "gui/$(id -u)" "$TPLIST"
echo "Scheduled: Dhan token refresh daily at 8:30 AM and 8:30 PM (log: paper/token.log)."
echo "Scheduled: paper trading every Monday-Friday at 9:05 AM."
echo "Logs: $DIR/paper/logs/   Test now with: launchctl kickstart gui/$(id -u)/$LABEL"
echo "Test the token job now with: launchctl kickstart gui/$(id -u)/$TLABEL ; then: cat paper/token.log"
