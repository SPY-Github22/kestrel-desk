# Mini Alexa Lockscreen

Offline, CPU-first voice & visual screen assistant for KDE Plasma Wayland.
Zero local LLMs; deterministic NLU + AT-SPI2/KWin/OCR vision + KDE D-Bus.

## Routing Map

| Area | Entry / Contract | Purpose |
| :--- | :--- | :--- |
| System contract | [CONTEXT.md](./CONTEXT.md) | Runtime inputs, Wayland/D-Bus invariants, global check |
| Daemon host | [src/daemon.py](./src/daemon.py) | Main service (`kestrel-desk.service`) & confirmation/clarification gates |
| CLI client | [src/cli.py](./src/cli.py) | Terminal IPC client (`~/.local/bin/alexa`) & offline fallback |
| Core NLU & IPC | [src/core/CONTEXT.md](./src/core/CONTEXT.md) | Intent parser, TF-IDF matcher, 90s context, SQLite routines, IPC |
| Voice pipeline | [src/voice/CONTEXT.md](./src/voice/CONTEXT.md) | Mic watchdog, Vosk wake (`"alexa"`), Whisper STT, TTS, Shazam |
| Desktop & Web | [src/desktop/CONTEXT.md](./src/desktop/CONTEXT.md) | App and Chrome launches, KWin tiling, input, clipboard, telemetry, audio, radio controls, DuckDuckGo |
| Screen vision | [src/vision/CONTEXT.md](./src/vision/CONTEXT.md) | 3-tier UI locator: KWin geometry -> AT-SPI2 -> Tesseract OCR |
| Wayland UI | [src/ui/CONTEXT.md](./src/ui/CONTEXT.md) | Desktop wake and lockscreen ring, 60 FPS pointer ray, tray and lock monitor |
| Media control | [src/media/CONTEXT.md](./src/media/CONTEXT.md) | Spotify MPRIS 2.0 playback & search |
| External bridges | [scripts/CONTEXT.md](./scripts/CONTEXT.md) | Quickshell lockscreen IPC triggers & wallpaper script |
| Test suite | [tests/](./tests/) | Subsystem-mirrored unit & integration tests |
| Link checker | [_tools/check_links.py](./_tools/check_links.py) | Verifies all markdown links across ICM contracts resolve |
| Android | [android/CONTEXT.md](./android/CONTEXT.md) | Compose, Chaquopy, native voice, permissions, and device checks |
| Windows | [src/windows/CONTEXT.md](./src/windows/CONTEXT.md) | Win32, pycaw, UIAutomation, SMTC, loopback TCP IPC, and `.exe` packaging |
| Steps A–C | [CONTINUATION.md](./CONTINUATION.md) | Implementation plan and verification |

## Verification Gate

- Links: `.venv/bin/python -I _tools/check_links.py`
- Compile: `.venv/bin/python -m py_compile src/*.py src/*/*.py scripts/*.py`
- Full suite: `.venv/bin/pytest -q`
- Service: `systemctl --user restart kestrel-desk.service`
