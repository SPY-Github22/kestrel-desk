#!/usr/bin/env bash
set -euo pipefail

ANDROID_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODEL="${WHISPER_MODEL_PATH:-$HOME/Downloads/ggml-base-q5_1.bin}"
MODEL_URL="https://huggingface.co/ggerganov/whisper.cpp/resolve/0b364b566045a405be7225ee1e415a073e04da77/ggml-base-q5_1.bin"
MODEL_SHA256="422f1ae452ade6f30a004d7e5c6a43195e4433bc370bf23fac9cc591f01a8898"
PYTHON="$(command -v python3.11 || true)"

if [[ -z "$PYTHON" ]]; then
    echo "Python 3.11 is required for the Android build." >&2
    exit 1
fi

mkdir -p "$(dirname "$MODEL")"
MODEL_TMP="${MODEL}.part"
if [[ ! -f "$MODEL" ]]; then
    echo "Downloading the quantized multilingual Whisper base model (~60 MB)..."
    echo "Partial downloads are kept at $MODEL_TMP and resumed on the next run."
    curl --fail --location --continue-at - \
        --retry 20 --retry-all-errors --retry-delay 3 --connect-timeout 30 \
        --output "$MODEL_TMP" "$MODEL_URL"
    ACTUAL_SHA256="$(sha256sum "$MODEL_TMP" | cut -d ' ' -f 1)"
    if [[ "$ACTUAL_SHA256" != "$MODEL_SHA256" ]]; then
        echo "Whisper model checksum mismatch; refusing to use the download." >&2
        rm -f "$MODEL_TMP"
        exit 1
    fi
    mv "$MODEL_TMP" "$MODEL"
else
    ACTUAL_SHA256="$(sha256sum "$MODEL" | cut -d ' ' -f 1)"
    if [[ "$ACTUAL_SHA256" != "$MODEL_SHA256" ]]; then
        echo "Model at $MODEL does not match the expected quantized Whisper base model." >&2
        exit 1
    fi
fi

GRADLE_ARGS=(
    "-PbuildPython=$PYTHON"
    "-PwhisperModel=$MODEL"
)
if [[ -n "${SPEAKER_MODEL_PATH:-}" ]]; then
    if [[ ! -f "$SPEAKER_MODEL_PATH" ]]; then
        echo "Speaker model file does not exist: $SPEAKER_MODEL_PATH" >&2
        exit 1
    fi
    GRADLE_ARGS+=("-PspeakerModel=$(realpath -- "$SPEAKER_MODEL_PATH")")
fi

# Reuse the successful local source checkout when available. This avoids a
# separate shallow Git clone for each Android ABI during CMake configuration.
shopt -s nullglob
for source in "$ANDROID_DIR"/app/.cxx/Debug/*/arm64-v8a/_deps/whisper-src; do
    if [[ -f "$source/CMakeLists.txt" ]]; then
        GRADLE_ARGS+=("-PwhisperSource=$source")
        break
    fi
done

cd "$ANDROID_DIR"
env -u ANDROID_SDK_ROOT ANDROID_HOME="$HOME/Android/Sdk" \
    ./gradlew --console=plain "${GRADLE_ARGS[@]}" assembleDebug

echo "APK: $ANDROID_DIR/app/build/outputs/apk/debug/app-debug.apk"
