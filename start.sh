#!/usr/bin/env bash
# Runner script for Mini Alexa Lockscreen Daemon
set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
cd "$DIR"
export PYTHONPATH="$DIR:${PYTHONPATH:-}"

echo "=== Starting Mini Alexa Lockscreen ==="
echo "Say 'Alexa' followed by your command (e.g., 'play bohemian rhapsody', 'volume up', 'pause')."
echo "Press Ctrl+C to stop."

exec "$DIR/.venv/bin/python" "$DIR/src/daemon.py" "$@"
