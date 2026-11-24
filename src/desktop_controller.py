"""Desktop and Text Automation Controller for Mini Alexa.

Provides app launching (e.g. KWrite notepad) and fast voice typing / text
injection into active Wayland/X11 windows using Qt clipboard and evdev UInput.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
import time
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

# Try importing evdev for kernel virtual keyboard input
try:
    import evdev
    from evdev import ecodes
    HAS_EVDEV = True
except ImportError:
    evdev = None
    ecodes = None
    HAS_EVDEV = False


class DesktopController:
    """Manages desktop application launching and simulated keyboard typing."""

    KEY_MAP = {
        "enter": getattr(ecodes, "KEY_ENTER", 28) if ecodes else 28,
        "return": getattr(ecodes, "KEY_ENTER", 28) if ecodes else 28,
        "backspace": getattr(ecodes, "KEY_BACKSPACE", 14) if ecodes else 14,
        "tab": getattr(ecodes, "KEY_TAB", 15) if ecodes else 15,
        "space": getattr(ecodes, "KEY_SPACE", 57) if ecodes else 57,
        "esc": getattr(ecodes, "KEY_ESC", 1) if ecodes else 1,
        "escape": getattr(ecodes, "KEY_ESC", 1) if ecodes else 1,
    }

    def __init__(self, uinput_device: Optional[Any] = None) -> None:
        """Initialize DesktopController with optional injected UInput device."""
        self._uinput: Optional[Any] = uinput_device
        self._lock = threading.Lock()
        self._failed_uinput = False

    def _get_uinput(self) -> Optional[Any]:
        """Lazily initialize and return the virtual keyboard device."""
        if not HAS_EVDEV or self._failed_uinput:
            return None

        if self._uinput is None:
            try:
                self._uinput = evdev.UInput(name="MiniAlexaVirtualKeyboard")
                logger.info("Initialized Mini Alexa virtual keyboard device.")
            except Exception as exc:
                self._failed_uinput = True
                logger.warning("Failed to initialize evdev UInput virtual keyboard: %s", exc)
                return None

        return self._uinput

    def launch_notepad(self) -> bool:
        """Launch the default text editor / notepad (KWrite or Kate) on KDE."""
        editor_bins = ["kwrite", "kate", "gedit", "mousepad"]
        resolved_bin = None
        for b in editor_bins:
            if shutil.which(b):
                resolved_bin = b
                break

        if not resolved_bin:
            logger.error("No supported text editor found on system.")
            return False

        try:
            subprocess.Popen(
                [resolved_bin],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            logger.info("Launched notepad application: %s", resolved_bin)
            time.sleep(0.35)
            return True
        except Exception as exc:
            logger.error("Failed to launch %s: %s", resolved_bin, exc)
            return False

    def copy_to_clipboard(self, text: str) -> bool:
        """Copy text to system clipboard using PyQt6 if available or wl-copy/xclip."""
        if not text:
            return False

        # Method 1: Qt Application clipboard (in-process, fastest on Wayland)
        try:
            from PyQt6.QtWidgets import QApplication

            app = QApplication.instance()
            if app:
                cb = app.clipboard()
                if cb:
                    cb.setText(text)
                    return True
        except Exception as exc:
            logger.debug("Qt clipboard set failed: %s", exc)

        # Method 2: wl-copy fallback
        if shutil.which("wl-copy"):
            try:
                proc = subprocess.Popen(
                    ["wl-copy"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                proc.communicate(input=text.encode("utf-8"), timeout=1.0)
                return True
            except Exception as exc:
                logger.debug("wl-copy fallback failed: %s", exc)

        # Method 3: xclip fallback
        if shutil.which("xclip"):
            try:
                proc = subprocess.Popen(
                    ["xclip", "-selection", "clipboard"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                proc.communicate(input=text.encode("utf-8"), timeout=1.0)
                return True
            except Exception as exc:
                logger.debug("xclip fallback failed: %s", exc)

        return False

    def paste(self) -> bool:
        """Inject Ctrl+V paste keystrokes into the active focused window."""
        with self._lock:
            ui = self._get_uinput()
            if not ui or not ecodes:
                logger.warning("Virtual keyboard unavailable; cannot simulate paste.")
                return False

            try:
                ctrl_key = ecodes.KEY_LEFTCTRL
                v_key = ecodes.KEY_V

                # Press Ctrl + V
                ui.write(ecodes.EV_KEY, ctrl_key, 1)
                ui.write(ecodes.EV_KEY, v_key, 1)
                ui.syn()
                time.sleep(0.015)

                # Release V + Ctrl
                ui.write(ecodes.EV_KEY, v_key, 0)
                ui.write(ecodes.EV_KEY, ctrl_key, 0)
                ui.syn()
                return True
            except Exception as exc:
                logger.error("Failed to inject paste keystroke: %s", exc)
                # Disaster recovery: ensure modifiers are released
                try:
                    ui.write(ecodes.EV_KEY, ecodes.KEY_LEFTCTRL, 0)
                    ui.write(ecodes.EV_KEY, ecodes.KEY_V, 0)
                    ui.syn()
                except Exception:
                    pass
                return False

    def type_text(self, text: str, append_space: bool = True) -> bool:
        """Type text into the active focused window via clipboard injection.

        If append_space is True, ensures trailing whitespace so streamed words flow naturally.
        """
        if not text:
            return False

        formatted = text
        if append_space and not formatted.endswith((" ", "\n", "\t")):
            formatted = f"{formatted} "

        if not self.copy_to_clipboard(formatted):
            logger.error("Failed to copy text to clipboard for typing.")
            return False

        time.sleep(0.02)
        return self.paste()

    def press_key(self, key_name: str) -> bool:
        """Simulate pressing a specific special key (e.g. 'enter', 'backspace')."""
        key_code = self.KEY_MAP.get(key_name.lower().strip())
        if not key_code:
            logger.warning("Unrecognized key name for simulation: %s", key_name)
            return False

        with self._lock:
            ui = self._get_uinput()
            if not ui or not ecodes:
                return False

            try:
                ui.write(ecodes.EV_KEY, key_code, 1)
                ui.syn()
                time.sleep(0.01)
                ui.write(ecodes.EV_KEY, key_code, 0)
                ui.syn()
                return True
            except Exception as exc:
                logger.error("Failed to press key %s: %s", key_name, exc)
                return False

    def close(self) -> None:
        """Cleanly close and destroy the virtual keyboard device."""
        with self._lock:
            if self._uinput is not None:
                try:
                    self._uinput.close()
                except Exception as exc:
                    logger.debug("Error closing virtual keyboard: %s", exc)
                self._uinput = None
