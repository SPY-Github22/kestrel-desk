# Windows Subsystem (`src/windows/`) — Under Development

## Purpose
Native Windows 10/11 backend selected by [../platform_factory.py](../platform_factory.py) when `sys.platform == "win32"`:
- [windows_system_controller.py](./windows_system_controller.py): `pycaw` audio/mic, WMI laptop brightness, `netsh` Wi-Fi, `psutil` battery, `powercfg`, `LockWorkStation`, `ImageGrab` screenshots, Start Menu `.lnk` discovery, and `pywin32` window tiling/closing.
- [windows_desktop_controller.py](./windows_desktop_controller.py): Win32 `SendInput` keyboard/mouse, clipboard, and Notepad launch.
- [windows_media_controller.py](./windows_media_controller.py): Windows SMTC (`winsdk`), `VK_MEDIA_*` keys, and `spotify:` URI launch.
- [windows_vision.py](./windows_vision.py): Win32 `EnumWindows` + `GetCursorPos` + Windows UI Automation (`uiautomation`) + `ImageGrab`/`pyzbar` QR.

## Packaging
- Developer setup: `windows/setup.ps1` + [../../requirements-windows.txt](../../requirements-windows.txt)
- Standalone `.exe` + Inno Setup: `windows/build_exe.ps1`, `windows/kestrel.spec`, `windows/installer.iss`

## Check
```bash
.venv/bin/python -m py_compile src/windows/*.py && .venv/bin/pytest -q tests/windows/
```
