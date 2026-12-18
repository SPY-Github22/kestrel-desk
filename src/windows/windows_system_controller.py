"""Windows 10/11 System, Audio, Power, App & Window Controller."""

from __future__ import annotations

import datetime
import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.core.web_targets import chrome_url
from src.desktop.system_controller import SavedNetworkTarget

logger = logging.getLogger(__name__)

_POWER_GUIDS = {
    "saver": "a1841308-3541-4fab-bc81-f71556f20b4a",
    "power_saver": "a1841308-3541-4fab-bc81-f71556f20b4a",
    "balanced": "381b4222-f694-41f0-9685-ff5bb260df2e",
    "performance": "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c",
}

_APP_ALIASES = {
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "edge": "msedge.exe",
    "firefox": "firefox.exe",
    "notepad": "notepad.exe",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "cmd": "cmd.exe",
    "powershell": "powershell.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "files": "explorer.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "settings": "ms-settings:",
    "spotify": "spotify.exe",
    "code": "code",
    "vscode": "code",
    "vs code": "code",
    "discord": "discord.exe",
}


class WindowsSystemController:
    """Native Windows system control via pycaw, pywin32, WMI, psutil, and netsh."""

    def __init__(
        self,
        screen_locator: Optional[Any] = None,
        popen_runner: Optional[Callable[..., Any]] = None,
        cmd_runner: Optional[Callable[..., subprocess.CompletedProcess]] = None,
    ) -> None:
        self.screen_locator = screen_locator
        self._popen = popen_runner or subprocess.Popen
        self._run = cmd_runner or subprocess.run
        self._app_index = self._discover_apps()

    def _discover_apps(self) -> Dict[str, str]:
        apps: Dict[str, str] = dict(_APP_ALIASES)
        if os.name != "nt":
            return apps
        roots = [
            Path(os.environ.get("ProgramData", r"C:\ProgramData")) / r"Microsoft\Windows\Start Menu\Programs",
            Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs",
        ]
        for root in roots:
            if not root.exists():
                continue
            for lnk in root.rglob("*.lnk"):
                key = re.sub(r"\s+", " ", lnk.stem.lower()).strip()
                if key and key not in apps:
                    apps[key] = str(lnk)
        return apps

    def list_known_app_names(self) -> List[str]:
        return sorted(self._app_index.keys())

    def _resolve_app_target(self, name: str) -> Optional[str]:
        clean = " ".join((name or "").lower().split()).strip()
        if not clean:
            return None
        if clean in self._app_index:
            return self._app_index[clean]
        for key, target in self._app_index.items():
            if clean in key:
                return target
        return shutil.which(clean) or shutil.which(f"{clean}.exe")

    def open_app(self, name: str, count: int = 1) -> Tuple[bool, str]:
        target = self._resolve_app_target(name)
        if not target:
            return False, f"I couldn't find an installed app called {name}."
        launched = 0
        for _ in range(max(1, min(count, 6))):
            try:
                if target.startswith("ms-") or target.lower().endswith(".lnk"):
                    os.startfile(target)  # type: ignore[attr-defined]
                else:
                    self._popen([target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                launched += 1
            except Exception as exc:
                logger.debug("Windows open_app failed for %s: %s", target, exc)
        if launched == 0:
            return False, f"Could not launch {name}."
        return True, f"Opening {name}." if launched == 1 else f"Opening {launched} {name} windows."

    def open_app_instances(self, name: str, count: int = 2) -> Tuple[bool, str, List[Any]]:
        ok, msg = self.open_app(name, count=count)
        windows = self.screen_locator._window_lister() if (ok and self.screen_locator) else []
        return ok, msg, windows

    def wait_for_window(self, name: str, timeout: float = 4.0) -> Tuple[bool, Optional[Any]]:
        deadline = time.monotonic() + timeout
        clean = (name or "").casefold()
        while time.monotonic() < deadline:
            if self.screen_locator is not None:
                for win in self.screen_locator._window_lister():
                    hay = f"{win.resource_class} {win.resource_name} {win.caption}".casefold()
                    if clean in hay and not win.minimized:
                        return True, win
            time.sleep(0.25)
        return False, None

    def open_in_chrome(self, target: str) -> Tuple[bool, str]:
        url = chrome_url(target)
        if not url:
            return False, "Opening in Chrome requires a valid HTTP or HTTPS address."
        chrome_bin = (
            shutil.which("chrome")
            or shutil.which("chrome.exe")
            or next(
                (p for p in (
                    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                ) if os.path.exists(p)),
                None,
            )
        )
        try:
            if chrome_bin:
                self._popen([chrome_bin, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif os.name == "nt":
                os.startfile(url)  # type: ignore[attr-defined]
            else:
                return False, "Google Chrome was not found."
            return True, f"Opening {url} in Chrome."
        except Exception as exc:
            return False, f"Could not open Chrome: {exc}"

    def _endpoint_volume(self, capture: bool = False):
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

        devices = AudioUtilities.GetMicrophone() if capture else AudioUtilities.GetSpeakers()
        interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        return interface.QueryInterface(IAudioEndpointVolume)

    def adjust_volume(self, op: str, value: int = 10) -> Tuple[bool, str]:
        try:
            vol = self._endpoint_volume(capture=False)
            current = round(vol.GetMasterVolumeLevelScalar() * 100)
            if op == "mute":
                vol.SetMute(1, None)
                return True, "Muted system audio."
            if op == "unmute":
                vol.SetMute(0, None)
                return True, "Unmuted system audio."
            if op == "toggle":
                muted = bool(vol.GetMute())
                vol.SetMute(0 if muted else 1, None)
                return True, "Unmuted system audio." if muted else "Muted system audio."
            if op == "set":
                target = max(0, min(100, int(value)))
            elif op == "up":
                target = max(0, min(100, current + int(value)))
            else:
                target = max(0, min(100, current - int(value)))
            vol.SetMasterVolumeLevelScalar(target / 100.0, None)
            return True, f"System volume set to {target} percent."
        except Exception as exc:
            return False, f"Could not adjust Windows volume: {exc}"

    def adjust_microphone(self, op: str) -> Tuple[bool, str]:
        try:
            mic = self._endpoint_volume(capture=True)
            muted = bool(mic.GetMute())
            if op == "status":
                return True, f"The microphone is {'muted' if muted else 'unmuted'}."
            if op == "mute":
                mic.SetMute(1, None)
                return True, "Microphone muted."
            if op == "unmute":
                mic.SetMute(0, None)
                return True, "Microphone unmuted."
            mic.SetMute(0 if muted else 1, None)
            return True, f"Microphone {'unmuted' if muted else 'muted'}."
        except Exception as exc:
            return False, f"Could not access Windows microphone: {exc}"

    def adjust_brightness(self, op: str, value: int = 10) -> Tuple[bool, str]:
        try:
            ps_script = (
                "$m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods -ErrorAction Stop;"
                "$b = (Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -ErrorAction Stop).CurrentBrightness;"
            )
            if op == "set":
                target_expr = f"[Math]::Max(5,[Math]::Min(100,{int(value)}))"
            elif op == "up":
                target_expr = f"[Math]::Max(5,[Math]::Min(100,$b + {int(value)}))"
            else:
                target_expr = f"[Math]::Max(5,[Math]::Min(100,$b - {int(value)}))"
            full = f"{ps_script} $t = {target_expr}; $m.WmiSetBrightness(1, $t); Write-Output $t"
            res = self._run(["powershell", "-NoProfile", "-Command", full], capture_output=True, text=True, timeout=4.0, check=False)
            if res.returncode == 0 and res.stdout.strip().isdigit():
                return True, f"Brightness set to {res.stdout.strip()} percent."
            return False, "Brightness control is only supported on built-in laptop displays."
        except Exception:
            return False, "Could not adjust screen brightness."

    def get_radio_state(self, kind: str) -> Optional[bool]:
        if kind == "wifi":
            res = self._run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True, timeout=3.0, check=False)
            if res.returncode != 0:
                return None
            return re.search(r"^\s*State\s*:\s*connected\b", res.stdout, re.IGNORECASE | re.MULTILINE) is not None
        return None

    def set_radio_power(self, kind: str, enable: bool) -> Tuple[bool, str]:
        if kind == "wifi":
            state = "enabled" if enable else "disabled"
            res = self._run(
                ["netsh", "interface", "set", "interface", "name=Wi-Fi", f"admin={state}"],
                capture_output=True, text=True, timeout=4.0, check=False,
            )
            if res.returncode == 0:
                return True, f"Wi-Fi {'enabled' if enable else 'disabled'}."
            if os.name == "nt":
                os.startfile("ms-settings:network-wifi")  # type: ignore[attr-defined]
                return True, "Opened Windows Wi-Fi settings."
            return False, "Could not toggle Wi-Fi."
        if os.name == "nt":
            os.startfile("ms-settings:bluetooth")  # type: ignore[attr-defined]
            return True, "Opened Windows Bluetooth settings."
        return False, "Bluetooth toggle requires Windows Settings."

    def list_saved_connections(self, kind: str) -> List[SavedNetworkTarget]:
        if kind != "wifi":
            return []
        res = self._run(["netsh", "wlan", "show", "profiles"], capture_output=True, text=True, timeout=3.0, check=False)
        if res.returncode != 0:
            return []
        targets: List[SavedNetworkTarget] = []
        for match in re.finditer(r"All User Profile\s*:\s*(.+)", res.stdout):
            name = match.group(1).strip()
            if name:
                targets.append(SavedNetworkTarget(radio="wifi", identifier=name, name=name, ssid=name))
        return targets

    def connect_saved(self, kind: str, identifier: str) -> Tuple[bool, str]:
        if kind != "wifi":
            if os.name == "nt":
                os.startfile("ms-settings:bluetooth")  # type: ignore[attr-defined]
                return True, f"Opened Bluetooth settings for {identifier}."
            return False, "Bluetooth connection requires Windows Settings."
        res = self._run(
            ["netsh", "wlan", "connect", f"name={identifier}"],
            capture_output=True, text=True, timeout=4.0, check=False,
        )
        if res.returncode == 0:
            return True, f"Connecting Wi-Fi to {identifier}."
        return False, f"Could not connect Wi-Fi to {identifier}."

    def set_power_profile(self, profile: str) -> Tuple[bool, str]:
        guid = _POWER_GUIDS.get((profile or "").lower())
        if not guid:
            return False, f"Unsupported power profile: {profile}."
        res = self._run(["powercfg", "/setactive", guid], capture_output=True, text=True, timeout=3.0, check=False)
        if res.returncode == 0:
            return True, f"Power profile set to {profile}."
        return False, "Could not switch Windows power plan."

    def toggle_night_light(self) -> Tuple[bool, str]:
        if os.name == "nt":
            os.startfile("ms-settings:nightlight")  # type: ignore[attr-defined]
            return True, "Opened Windows Night Light settings."
        return False, "Night Light is only available on Windows."

    def lock_screen(self) -> Tuple[bool, str]:
        try:
            import ctypes

            ctypes.windll.user32.LockWorkStation()
            return True, "Locking screen."
        except Exception as exc:
            return False, f"Could not lock Windows screen: {exc}"

    def take_screenshot(self) -> Tuple[bool, str]:
        try:
            from PIL import ImageGrab

            shots = Path.home() / "Pictures" / "Screenshots"
            shots.mkdir(parents=True, exist_ok=True)
            out = shots / f"kestrel_{datetime.datetime.now():%Y-%m-%d_%H-%M-%S}.png"
            ImageGrab.grab(all_screens=True).save(out)
            return True, f"Screenshot saved to {out.name}."
        except Exception as exc:
            return False, f"Could not take screenshot: {exc}"

    def get_battery_status(self) -> Tuple[bool, str]:
        try:
            import psutil

            bat = psutil.sensors_battery()
            if bat is None:
                return True, "No battery detected (desktop power)."
            state = "charging" if bat.power_plugged else "on battery"
            return True, f"Battery is at {int(round(bat.percent))} percent ({state})."
        except Exception as exc:
            return False, f"Battery status unavailable: {exc}"

    def get_time_summary(self) -> str:
        now = datetime.datetime.now()
        hour = now.hour % 12 or 12
        ampm = "AM" if now.hour < 12 else "PM"
        return f"It's {hour}:{now.minute:02d} {ampm} on {now.strftime('%A, %B')} {now.day}."

    def window_action(self, action: str, app: Optional[str] = None) -> Tuple[bool, str]:
        try:
            import win32con
            import win32gui
        except ImportError:
            return False, "pywin32 is required for Windows window control."

        hwnd = self._find_hwnd(app)
        if not hwnd:
            return False, f"I couldn't find an open window{f' for {app}' if app else ''}."
        if action in ("focus", "restore"):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(hwnd)
            return True, f"Focused {app or 'window'}."
        if action == "minimize":
            win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
            return True, f"Minimized {app or 'window'}."
        if action == "maximize":
            win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
            return True, f"Maximized {app or 'window'}."
        if action == "close":
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            return True, f"Closed {app or 'window'}."
        if action in ("snap_left", "snap_right"):
            return self._snap_hwnd(hwnd, "left" if action == "snap_left" else "right")
        return False, f"Unsupported window action: {action}."

    def split_windows_half(self, windows: List[Any], side: str = "left", ratio: float = 0.5) -> Tuple[bool, str]:
        try:
            import win32api
            import win32gui
        except ImportError:
            return False, "pywin32 is required for window tiling."
        if not windows:
            return False, "No windows available to tile."
        hwnd = int(getattr(windows[0], "internal_id", 0) or win32gui.GetForegroundWindow())
        return self._snap_hwnd(hwnd, side, ratio)

    def _snap_hwnd(self, hwnd: int, side: str, ratio: float = 0.5) -> Tuple[bool, str]:
        import win32api
        import win32con
        import win32gui

        mon = win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST)
        wx, wy, wr, wb = win32api.GetMonitorInfo(mon)["Work"]
        total_w = wr - wx
        total_h = wb - wy
        w = max(200, int(total_w * ratio))
        x = wx if side == "left" else wr - w
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        win32gui.MoveWindow(hwnd, x, wy, w, total_h, True)
        return True, f"Snapped window to the {side}."

    @staticmethod
    def _find_hwnd(app: Optional[str]) -> Optional[int]:
        import win32gui

        if not app:
            return win32gui.GetForegroundWindow() or None
        target = app.casefold()
        found: List[int] = []

        def _enum(hwnd, _):
            if win32gui.IsWindowVisible(hwnd):
                title = (win32gui.GetWindowText(hwnd) or "").casefold()
                if target in title:
                    found.append(hwnd)

        win32gui.EnumWindows(_enum, None)
        return found[0] if found else None

    def run_in_terminal(self, command: str) -> Tuple[bool, str]:
        if not command or not command.strip():
            return False, "Specify a command to run."
        try:
            self._popen(["powershell", "-NoExit", "-Command", command])
            return True, "Running command in PowerShell."
        except Exception as exc:
            return False, f"Could not launch PowerShell: {exc}"
