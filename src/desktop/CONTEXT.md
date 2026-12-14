# Desktop Subsystem — OS, Input, Timers, Telemetry & Web Q&A

## Purpose
All non-media local desktop actuation, timers, read-only hardware telemetry, and privacy-guarded DuckDuckGo Q&A.

## Invariants
- `open_app()` only launches indexed GUI `.desktop` entries or `_SAFE_GUI_FALLBACK_BINS` (never arbitrary CLI tools or power entries).
- `web_search.py` is read-only (`cookies={}`, no JS) and blocks sensitive PII/secrets before any HTTP call.
- Wi-Fi and Bluetooth mutations require daemon confirmation. Radio power commands apply an explicit on/off state and read it back. Named connections resolve to a saved NetworkManager Wi-Fi profile or paired BlueZ device before confirmation. The controller checks the target again before applying it and verifies connectivity afterward.
- Clipboard text is read on demand with byte and time limits. Readback stays local and clipboard contents stay out of shared UI and history. Clipboard web lookups check the full text before querying DuckDuckGo.
- `system_telemetry.py` is strictly read-only with cooldown-gated alerts.

## Modules
- `system_controller.py` — `.desktop` and Chrome launching, KWin window controls, brightness, Night Light, power profiles, audio and radio controls, battery, lock, screenshots
- `notes_session.py` — Durable notes recovery, separate editor preview, focus checks and clipboard restoration
- `linux_platform_adapter.py` — KDE action dispatch using the shared router while retaining compositor-bound confirmation
- `desktop_controller.py` — Notepad launch, clipboard reading and typing, `evdev.UInput` virtual keyboard, pointer (`click_at`), and wheel (`scroll`)
- `browser_controller.py` — Chrome tab selection and guidance, stable tab identity for confirmed closes, and the last-tab guard
- `timer_manager.py` — `TimerManager` bounded countdowns
- `reminder_manager.py` — persisted wall-clock reminders, local time zones, and startup catch-up
- `meet_controller.py` — page-scoped Google Meet code entry, media state checks, and lobby joins
- `system_telemetry.py` — CPU/RAM/disk stats & `SystemTelemetryMonitor`
- `web_search.py` — `WebSearchClient` DuckDuckGo Instant Answer + Lite Q&A

## Check
```bash
.venv/bin/python -m py_compile src/desktop/*.py && .venv/bin/pytest -q tests/desktop/
```
