#!/usr/bin/env bash
# =============================================================================
# Mini Alexa Lockscreen & Desktop Voice Assistant Activator
# Toggles Mini Alexa on/off in the background without needing a terminal.
# =============================================================================

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
VENV_PY="$PROJECT_DIR/.venv/bin/python"
ICON="$PROJECT_DIR/assets/alexa.png"
LOG_FILE="$HOME/.local/state/mini-alexa.log"

mkdir -p "$HOME/.local/state"

# 1. Prefer managing via systemd user service if available
if command -v systemctl >/dev/null 2>&1; then
    if systemctl --user is-active --quiet mini-alexa.service; then
        systemctl --user stop mini-alexa.service
        notify-send -i "$ICON" "Mini Alexa" "Mini Alexa deactivated."
        exit 0
    elif [ -f "$HOME/.config/systemd/user/mini-alexa.service" ]; then
        systemctl --user start mini-alexa.service
        notify-send -i "$ICON" "Mini Alexa" "Mini Alexa active! Say 'Alexa' anytime."
        exit 0
    fi
fi

# 2. Fallback to direct process management
PID=$(pgrep -f "src/daemon.py" | head -n 1)

if [ -n "$PID" ]; then
    kill -TERM "$PID" 2>/dev/null
    notify-send -i "$ICON" "Mini Alexa" "Mini Alexa deactivated."
    exit 0
fi

# Launch in background with Wayland / audio environment
notify-send -i "$ICON" "Mini Alexa" "Mini Alexa active! Say 'Alexa' anytime."
cd "$PROJECT_DIR" || exit 1
export PYTHONPATH="$PROJECT_DIR:${PYTHONPATH:-}"
export PYTHONUNBUFFERED=1
export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-1}"
export DISPLAY="${DISPLAY:-:0}"
nohup "$VENV_PY" "$PROJECT_DIR/src/daemon.py" >> "$LOG_FILE" 2>&1 &
disown

exit 0
