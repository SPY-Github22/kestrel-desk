# UI Subsystem — Wayland Overlays & Tray

## Purpose
Floating lockscreen emblem, transient desktop wake feedback, 60 FPS click-through cyan pointer ray, and system tray / ScreenSaver lock monitor.

## Invariants
- All `QWidget` UI calls must execute on Qt's main GUI thread via Qt signals.
- Overlays use `WindowTransparentForInput | WindowDoesNotAcceptFocus` so target windows never lose Wayland focus.
- On the desktop, the ring follows the current interaction and stays visible while a pointer animation is active. A new interaction cancels the previous response timeout.
- The floating panel wraps up to five lines and elides overflow. Speech and IPC use the original reply.

## Modules
- `circle_widget.py` — `AlexaLockscreenWidget`, `GlowingCircle`, `CircleState`
- `screen_pointer_overlay.py` — `ScreenPointerOverlay` & `compute_shaky_ray_points()`
- `tray_icon.py` — `MiniAlexaTrayIcon` & `LockscreenMonitor`

## Check
```bash
.venv/bin/python -m py_compile src/ui/*.py && .venv/bin/pytest -q tests/ui/
```
