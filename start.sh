#!/usr/bin/env bash
# Runner script for Mini Alexa Lockscreen Daemon
set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
cd "$DIR"

echo "=== Starting Mini Alexa Lockscreen ==="
echo "Say 'Alexa' followed by your command (e.g., 'play bohemian rhapsody', 'volume up', 'pause')."
echo "Press Ctrl+C to stop."

exec "$DIR/.venv/bin/python" -m src.daemon "$@"
