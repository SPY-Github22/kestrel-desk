# Vision Subsystem — 3-Tier Screen UI Targeting

## Purpose
Resolves screen UI targets `(x, y)` on KDE Plasma Wayland without any cloud or local VLM/LLM:
1. **Tier 1:** KWin D-Bus window & Breeze/CSD titlebar geometry (`screen_locator.py`)
2. **Tier 2:** AT-SPI2 semantic accessibility tree (`atspi_locator.py`)
3. **Tier 3:** Dark-mode auto-inverted Tesseract OCR (`OcrTargetFinder` in `screen_locator.py`)

The daemon samples the active window and cursor together once per second while unlocked. It keeps the eight most recent window or title transitions in memory and measures pointer movement over 1.5 seconds. Screen reading and pointer inspection use on-demand captures when needed.

- `alexa "where is my mouse"` reports global coordinates. `alexa "what's under my mouse"` identifies the smallest matching accessible element or reads a 360 × 120 region around the pointer.
- `alexa "what did I have open before this"` recalls the previous active window or title.
- `alexa "summarize my screen"` selects representative lines. `alexa "read everything on my screen"` reads the cleaned text in order. On dense screens, `alexa "read my screen"` asks which mode to use and answers from the same capture.
- `alexa "open that link"` checks the recent link or scans for a visible target. Caution prompts name the destination and reason. A navigable unsafe target requires the explicit reply `open unsafe link`.
- `alexa "check redirects for https://bit.ly/example"` explicitly requests a bounded network preview for a recognized shortener. Ordinary safety checks use offline inspection.

## Invariants
- `KWinWindowProvider` binds unique per-process D-Bus service `org.minialexa.ScreenLocator.p{pid}`
- `ScreenLocator._match_score` ranks exact `resource_class`/`resource_name` above captions and excludes terminal titles for non-terminal targets
- Chrome tab lookups in [browser_tabs.py](./browser_tabs.py) bind native AT-SPI tab controls to a verified KWin Chrome window. Page content and window geometry are excluded as tab targets.

## Check
```bash
.venv/bin/python -m py_compile src/vision/*.py && .venv/bin/pytest -q tests/vision/
```
