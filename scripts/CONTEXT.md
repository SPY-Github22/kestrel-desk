# Quickshell & Utility Scripts

## Purpose
External IPC bridges invoked by Quickshell (`~/.local/share/quickshell-lockscreen/components/AlexaLockscreenWidget.qml`) and lockscreen wallpaper setup.

## Invariant
Keep filenames (`ipc_bridge.py`, `toggle_trigger.py`, `wake_trigger.py`) stable because Quickshell invokes their exact paths.

## Check
```bash
.venv/bin/python -m py_compile scripts/*.py
```
