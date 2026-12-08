# Mini Alexa Lockscreen

Offline, CPU-first voice & visual screen assistant for KDE Plasma Wayland.
Zero local LLMs; deterministic intent routing + KDE D-Bus + Tesseract OCR.

## Routing Map

| Area | Entry Point | Purpose |
| :--- | :--- | :--- |
| System contract | [CONTEXT.md](./CONTEXT.md) | Inputs, Wayland/D-Bus invariants, and verification checks |
| Voice pipeline | [src/voice_engine.py](./src/voice_engine.py) | Vosk wake word ("Alexa"), faster-whisper STT, edge-tts/espeak |
| Intent parser | [src/intent_parser.py](./src/intent_parser.py) | Deterministic regex + compound command chaining |
| Approx NLU | [src/phrase_matcher.py](./src/phrase_matcher.py) | CPU char n-gram TF-IDF paraphrase & slot matching |
| Context memory | [src/conversation_context.py](./src/conversation_context.py) | Sliding 90s multi-turn entity & reference memory |
| System & apps | [src/system_controller.py](./src/system_controller.py) | `.desktop` app launcher, KWin windows, KDE D-Bus hardware |
| Timers | [src/timer_manager.py](./src/timer_manager.py) | Background countdown timers & spoken alerts |
| Screen locator | [src/screen_locator.py](./src/screen_locator.py) | KWin geometry + Tesseract OCR UI coordinate finder |
| Pointer overlay | [src/screen_pointer_overlay.py](./src/screen_pointer_overlay.py) | 60 FPS transparent click-through shaky cyan ray canvas |
| Desktop input | [src/desktop_controller.py](./src/desktop_controller.py) | Notepad launch, Qt clipboard typing, `evdev.UInput` input |
| Lockscreen UI | [src/circle_widget.py](./src/circle_widget.py) | Floating Alexa ring + `kwinrulesrc` top-center overlay |
| Tray & lock | [src/tray_icon.py](./src/tray_icon.py) | System tray item & ScreenSaver/Quickshell lock monitor |
| Spotify / media | [src/spotify_controller.py](./src/spotify_controller.py) | MPRIS 2.0 D-Bus playback & Web search resolution |
| Song ID | [src/song_recognizer.py](./src/song_recognizer.py) | Acoustic fingerprinting via Shazamio |
| IPC & CLI | [src/ipc_server.py](./src/ipc_server.py) | UNIX socket server (`$XDG_RUNTIME_DIR/mini-alexa/events.sock`) |
| CLI entrypoint | [src/cli.py](./src/cli.py) | Terminal command client & offline fallback |
| Daemon host | [src/daemon.py](./src/daemon.py) | Main service wiring `mini-alexa.service` |
| Tests | [tests/](./tests/) | Offscreen Qt & mocked unit/integration pytest suite |

## Verification Gate

- Compile check: `.venv/bin/python -m py_compile src/*.py`
- Full suite: `.venv/bin/pytest -q`
- Service health: `systemctl --user restart mini-alexa.service`
