# UI Subsystem — Wayland Overlays & Tray

## Purpose
Floating lockscreen emblem, 60 FPS click-through cyan pointer ray, and system tray / ScreenSaver lock monitor.

## Invariants
- All `QWidget` UI calls must execute on Qt's main GUI thread via Qt signals.
- Overlays use `WindowTransparentForInput | WindowDoesNotAcceptFocus` so target windows never lose Wayland focus.

## Modules
- `circle_widget.py` — `AlexaLockscreenWidget`, `GlowingCircle`, `CircleState`
- `screen_pointer_overlay.py` — `ScreenPointerOverlay` & `compute_shaky_ray_points()`
- `tray_icon.py` — `MiniAlexaTrayIcon` & `LockscreenMonitor`

## Check
```bash
.venv/bin/python -m py_compile src/ui/*.py && .venv/bin/pytest -q tests/ui/
```
