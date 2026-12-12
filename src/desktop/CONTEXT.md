# Desktop Subsystem — OS, Input, Timers, Telemetry & Web Q&A

## Purpose
All non-media local desktop actuation, timers, read-only hardware telemetry, and privacy-guarded DuckDuckGo Q&A.

## Invariants
- `open_app()` only launches indexed GUI `.desktop` entries or `_SAFE_GUI_FALLBACK_BINS` (never arbitrary CLI tools or power entries).
- `web_search.py` is read-only (`cookies={}`, no JS) and blocks sensitive PII/secrets before any HTTP call.
- `system_telemetry.py` is strictly read-only with cooldown-gated alerts.

## Modules
- `system_controller.py` — `.desktop` launcher, KWin window tiling/focus, brightness, Night Light, `powerprofilesctl`, battery, lock, screenshots
- `desktop_controller.py` — Notepad launch, clipboard typing, `evdev.UInput` virtual keyboard, pointer (`click_at`), and wheel (`scroll`)
- `timer_manager.py` — `TimerManager` bounded countdowns
- `system_telemetry.py` — CPU/RAM/disk stats & `SystemTelemetryMonitor`
- `web_search.py` — `WebSearchClient` DuckDuckGo Instant Answer + Lite Q&A

## Check
```bash
.venv/bin/python -m py_compile src/desktop/*.py && .venv/bin/pytest -q tests/desktop/
```
