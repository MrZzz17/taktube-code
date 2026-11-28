#!/usr/bin/env bash
# Keep the TakTube/Doeda referer proxy on :8765.
# LaunchAgent runs the copy under ~/Library/Application Support/taktube-proxy
# (macOS blocks LaunchAgents from executing scripts inside Documents/).
set -euo pipefail
APP="${HOME}/Library/Application Support/taktube-proxy"
exec /bin/bash "$APP/run.sh"
