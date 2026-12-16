#!/usr/bin/env bash
# Interactive setup script for Kestrel Desk.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
cd "$DIR"

WAKE_WORD=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --wake-word)
            WAKE_WORD="${2:-}"
            shift 2
            ;;
        -h|--help)
            echo "Usage: ./setup.sh [--wake-word <word>]"
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            exit 1
            ;;
    esac
done

if [[ -z "$WAKE_WORD" ]]; then
    echo "Note: Wake word must be a correctly spelled English word (e.g., hey kestrel, kestrel, jarvis, alexa)."
    read -r -p "Choose your wake word [hey kestrel]: " INPUT_WAKE || true
    WAKE_WORD="${INPUT_WAKE:-hey kestrel}"
fi

# Normalize whitespace and lowercase
WAKE_WORD="$(python3 -c 'import sys; print(" ".join(sys.argv[1].strip().lower().split()) or "hey kestrel")' "$WAKE_WORD")"
echo "Using wake word: \"$WAKE_WORD\""

# 1. Create virtual environment and install dependencies
if [[ ! -d ".venv" ]]; then
    echo "Creating Python virtual environment (.venv)..."
    python3 -m venv .venv
fi
echo "Installing Python dependencies from requirements.txt..."
.venv/bin/pip install --upgrade pip -q
.venv/bin/pip install -r requirements.txt

# 2. Download Vosk wake-word model if not already present
MODEL_DIR="$DIR/models/vosk-model-small-en-us-0.15"
if [[ ! -d "$MODEL_DIR" ]]; then
    echo "Downloading offline Vosk English model..."
    mkdir -p "$DIR/models"
    ZIP_PATH="$DIR/models/vosk-model-small-en-us-0.15.zip"
    MODEL_URL="https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"
    if command -v curl >/dev/null 2>&1; then
        curl -fL -o "$ZIP_PATH" "$MODEL_URL"
    elif command -v wget >/dev/null 2>&1; then
        wget -O "$ZIP_PATH" "$MODEL_URL"
    else
        echo "Error: curl or wget is required to download the Vosk model." >&2
        exit 1
    fi
    .venv/bin/python -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])' "$ZIP_PATH" "$DIR/models"
    rm -f "$ZIP_PATH"
else
    echo "Vosk model already present at $MODEL_DIR"
fi

# 2b. Download offline Piper neural voice model (en_US-amy-medium)
PIPER_DIR="$DIR/models/piper"
PIPER_MODEL="$PIPER_DIR/en_US-amy-medium.onnx"
PIPER_CFG="$PIPER_DIR/en_US-amy-medium.onnx.json"
if [[ ! -f "$PIPER_MODEL" || ! -f "$PIPER_CFG" ]]; then
    echo "Downloading offline Piper female voice model (en_US-amy-medium)..."
    mkdir -p "$PIPER_DIR"
    PIPER_BASE="https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en/en_US/amy/medium"
    if command -v curl >/dev/null 2>&1; then
        curl -fL -o "$PIPER_MODEL" "$PIPER_BASE/en_US-amy-medium.onnx"
        curl -fL -o "$PIPER_CFG" "$PIPER_BASE/en_US-amy-medium.onnx.json"
    elif command -v wget >/dev/null 2>&1; then
        wget -O "$PIPER_MODEL" "$PIPER_BASE/en_US-amy-medium.onnx"
        wget -O "$PIPER_CFG" "$PIPER_BASE/en_US-amy-medium.onnx.json"
    fi
else
    echo "Piper voice model already present at $PIPER_MODEL"
fi

# 3. Create or update config.json with chosen wake word
.venv/bin/python - "$DIR" "$WAKE_WORD" <<'PY'
import json
import sys
from pathlib import Path

root = Path(sys.argv[1])
wake_word = sys.argv[2]
cfg_path = root / "config.json"
example_path = root / "config.example.json"

if cfg_path.is_file():
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
elif example_path.is_file():
    data = json.loads(example_path.read_text(encoding="utf-8"))
else:
    data = {}

data["wake_word"] = wake_word
data.setdefault("use_neural_tts", False)
cfg_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
PY

echo ""
echo "Setup complete!"
echo "  Run in terminal: ./start.sh"
echo "  Install systemd service:"
echo "    mkdir -p ~/.config/systemd/user"
echo "    sed \"s|%h/kestrel-desk|\$PWD|g\" kestrel-desk.service > ~/.config/systemd/user/kestrel-desk.service"
echo "    systemctl --user daemon-reload && systemctl --user enable --now kestrel-desk.service"
