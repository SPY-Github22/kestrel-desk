#!/usr/bin/env bash
# Runner script for Mini Alexa Lockscreen Daemon
set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
cd "$DIR"
export PYTHONPATH="$DIR:${PYTHONPATH:-}"

WAKE_WORD="hey kestrel"
if [ -f "$DIR/config.json" ] && [ -x "$DIR/.venv/bin/python" ]; then
    WAKE_WORD="$("$DIR/.venv/bin/python" -c 'import json, sys; print(json.load(open(sys.argv[1])).get("wake_word", "hey kestrel"))' "$DIR/config.json" 2>/dev/null || echo "hey kestrel")"
fi

echo "=== Starting Kestrel Desk ==="
echo "Say '$WAKE_WORD' followed by your command (e.g., 'play bohemian rhapsody', 'volume up', 'pause')."
echo "Press Ctrl+C to stop."

exec "$DIR/.venv/bin/python" "$DIR/src/daemon.py" "$@"
