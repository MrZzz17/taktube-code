#!/usr/bin/env bash
# Install LaunchAgent for TakTube Telegram bot (KeepAlive).
set -euo pipefail

LABEL="com.personal.taktube-telegram-bot"
PLIST="$HOME/Library/LaunchAgents/${LABEL}.plist"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
LOG_DIR="$ROOT/logs"
BOT="$ROOT/taktube_telegram_bot.py"
PY="/opt/homebrew/bin/python3"
[[ -x "$PY" ]] || PY="$(command -v python3)"

mkdir -p "$LOG_DIR" "$HOME/Library/LaunchAgents" "$ROOT/scripts/automation/data"

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PY}</string>
    <string>${BOT}</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${ROOT}</string>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>${LOG_DIR}/taktube_telegram_bot.log</string>
  <key>StandardErrorPath</key>
  <string>${LOG_DIR}/taktube_telegram_bot.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)/${LABEL}" 2>/dev/null || true
launchctl unload "$PLIST" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST" 2>/dev/null || launchctl load "$PLIST"
launchctl kickstart -k "gui/$(id -u)/${LABEL}" 2>/dev/null || true
echo "Installed and started: $LABEL"
echo "Logs: $LOG_DIR/taktube_telegram_bot.log"
