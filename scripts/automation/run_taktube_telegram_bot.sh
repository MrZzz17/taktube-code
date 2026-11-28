#!/usr/bin/env bash
# Run TakTube Telegram bot (loads secrets from Random/.env).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
exec python3 "$ROOT/taktube_telegram_bot.py"
