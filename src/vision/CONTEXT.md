# Vision Subsystem — 3-Tier Screen UI Targeting

## Purpose
Resolves screen UI targets `(x, y)` on KDE Plasma Wayland without any cloud or local VLM/LLM:
1. **Tier 1:** KWin D-Bus window & Breeze/CSD titlebar geometry (`screen_locator.py`)
2. **Tier 2:** AT-SPI2 semantic accessibility tree (`atspi_locator.py`)
3. **Tier 3:** Dark-mode auto-inverted Tesseract OCR (`OcrTargetFinder` in `screen_locator.py`)

## Invariants
- `KWinWindowProvider` binds unique per-process D-Bus service `org.minialexa.ScreenLocator.p{pid}`
- `ScreenLocator._match_score` ranks exact `resource_class`/`resource_name` above captions and excludes terminal titles for non-terminal targets
- Chrome tab lookups in [browser_tabs.py](./browser_tabs.py) bind native AT-SPI tab controls to a verified KWin Chrome window. Page content and window geometry are excluded as tab targets.

## Check
```bash
.venv/bin/python -m py_compile src/vision/*.py && .venv/bin/pytest -q tests/vision/
```
