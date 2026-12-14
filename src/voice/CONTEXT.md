# Voice Subsystem — Wake, STT, TTS & Song ID

## Purpose
16 kHz microphone capture with Bluetooth/silence auto-rebind, Vosk wake-word detection (`"alexa"`), `faster-whisper` multilingual STT, neural/espeak TTS, and Shazamio song fingerprinting.

## Inputs
- `../../models/vosk-model-small-en-us-0.15/`
- `../../assets/wake_chime.wav`

## Modules
- `voice_engine.py` — `VoiceEngine`, `TTSFeedback`, `VoiceState`
- `speaker_verifier.py` — CPU ONNX speaker embeddings and owner checks before command transcription
- `enroll_voice.py` — terminal-only recording and creation of the read-only owner voiceprint
- `notes_capture.py` — Continuous RMS segmentation and queued CPU transcription with prompt continuity
- `song_recognizer.py` — `SongRecognizer`, `RecognizedSong`

## Check
```bash
.venv/bin/python -m py_compile src/voice/*.py && .venv/bin/pytest -q tests/voice/
```
