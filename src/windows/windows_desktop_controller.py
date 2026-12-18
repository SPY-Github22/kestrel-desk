"""Windows 10/11 Input Injection, Clipboard & Notepad Launcher."""

from __future__ import annotations

import logging
import os
import subprocess
import time
from typing import Optional, Tuple

logger = logging.getLogger(__name__)


class WindowsDesktopController:
    """Simulates keyboard/mouse input via Win32 SendInput and manages Windows clipboard."""

    def launch_notepad(self) -> Tuple[bool, str]:
        try:
            subprocess.Popen(["notepad.exe"])
            return True, "Opening Notepad."
        except OSError as exc:
            return False, f"Could not launch Notepad: {exc}"

    def read_clipboard_text(self) -> Tuple[bool, str]:
        try:
            from PyQt6.QtCore import QCoreApplication
            from PyQt6.QtGui import QGuiApplication

            if isinstance(QCoreApplication.instance(), QGuiApplication):
                text = (QGuiApplication.clipboard().text() or "").strip()
                if text:
                    return True, text[:8192]
        except Exception:
            pass
        if os.name == "nt":
            try:
                import win32clipboard
                import win32con

                win32clipboard.OpenClipboard()
                try:
                    if not win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                        return False, "The clipboard has no plain text."
                    data = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
                finally:
                    win32clipboard.CloseClipboard()
                text = str(data or "").strip()
                return (True, text[:8192]) if text else (False, "The clipboard is empty.")
            except Exception as exc:
                return False, f"Could not read clipboard: {exc}"
        return False, "The clipboard has no plain text."

    def type_text(self, text: str, append_space: bool = True) -> bool:
        payload = text if not append_space or text.endswith((" ", "\n", "\t")) else f"{text} "
        if os.name != "nt":
            return False
        try:
            import ctypes
            from ctypes import wintypes

            INPUT_KEYBOARD = 1
            KEYEVENTF_UNICODE = 0x0004
            KEYEVENTF_KEYUP = 0x0002

            class KEYBDINPUT(ctypes.Structure):
                _fields_ = [
                    ("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
                ]

            class _INPUT_UNION(ctypes.Union):
                _fields_ = [("ki", KEYBDINPUT)]

            class INPUT(ctypes.Structure):
                _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]

            for ch in payload:
                code = ord(ch)
                down = INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=KEYBDINPUT(0, code, KEYEVENTF_UNICODE, 0, None)))
                up = INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=KEYBDINPUT(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, None)))
                ctypes.windll.user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(INPUT))
                ctypes.windll.user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(INPUT))
            return True
        except Exception as exc:
            logger.debug("Windows type_text failed: %s", exc)
            return False

    def press_key(self, key: str) -> bool:
        vk_map = {"enter": 0x0D, "return": 0x0D, "backspace": 0x08, "tab": 0x09, "space": 0x20, "escape": 0x1B}
        vk = vk_map.get((key or "").lower())
        if vk is None or os.name != "nt":
            return False
        try:
            import ctypes

            ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
            ctypes.windll.user32.keybd_event(vk, 0, 2, 0)
            return True
        except Exception:
            return False

    def paste_at_end(self) -> bool:
        if os.name != "nt":
            return False
        try:
            import ctypes

            VK_CONTROL, VK_END, VK_V = 0x11, 0x23, 0x56
            u32 = ctypes.windll.user32
            u32.keybd_event(VK_CONTROL, 0, 0, 0)
            u32.keybd_event(VK_END, 0, 0, 0)
            u32.keybd_event(VK_END, 0, 2, 0)
            u32.keybd_event(VK_V, 0, 0, 0)
            u32.keybd_event(VK_V, 0, 2, 0)
            u32.keybd_event(VK_CONTROL, 0, 2, 0)
            return True
        except Exception:
            return False

    def click_at(self, x: int, y: int) -> bool:
        if os.name != "nt":
            return False
        try:
            import ctypes

            u32 = ctypes.windll.user32
            u32.SetCursorPos(int(x), int(y))
            time.sleep(0.03)
            u32.mouse_event(0x0002, 0, 0, 0, 0)
            u32.mouse_event(0x0004, 0, 0, 0, 0)
            return True
        except Exception:
            return False

    def scroll(self, up: bool = True, clicks: int = 3) -> bool:
        if os.name != "nt":
            return False
        try:
            import ctypes

            delta = 120 * clicks if up else -120 * clicks
            ctypes.windll.user32.mouse_event(0x0800, 0, 0, delta, 0)
            return True
        except Exception:
            return False
