"""Desktop and Text Automation Controller for Mini Alexa.

Provides app launching (e.g. KWrite notepad) and fast voice typing / text
injection into active Wayland/X11 windows using Qt clipboard and evdev UInput.
"""

from __future__ import annotations

import logging
import os
import selectors
import shutil
import subprocess
import threading
import time
import unicodedata
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

# Try importing evdev for kernel virtual keyboard & pointer input
try:
    import evdev
    from evdev import AbsInfo, ecodes
    HAS_EVDEV = True
except ImportError:
    evdev = None
    AbsInfo = None
    ecodes = None
    HAS_EVDEV = False


_CLIPBOARD_MAX_BYTES = 8192


def format_clipboard_readout(text: str, max_chars: int = 500) -> str:
    """Render clipboard data as bounded plain text for speech or terminal output."""
    plain = "".join(" " if unicodedata.category(char) in ("Cc", "Cf") else char for char in text)
    plain = " ".join(plain.split())
    return plain if len(plain) <= max_chars else plain[:max_chars].rstrip() + "…"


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

    def __init__(
        self,
        uinput_device: Optional[Any] = None,
        pointer_device: Optional[Any] = None,
        wheel_device: Optional[Any] = None,
        screen_size: Optional[tuple[int, int]] = None,
    ) -> None:
        """Initialize DesktopController with optional injected UInput devices."""
        self._uinput: Optional[Any] = uinput_device
        self._pointer: Optional[Any] = pointer_device
        self._wheel: Optional[Any] = wheel_device
        self._screen_size = screen_size
        self._lock = threading.Lock()
        self._failed_uinput = False
        self._failed_pointer = False
        self._failed_wheel = False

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

    def read_clipboard_text(self) -> tuple[bool, str]:
        """Read the regular text clipboard with a bounded transfer and wait."""
        if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE") == "wayland":
            wl_paste = shutil.which("wl-paste")
            command = [wl_paste, "--type", "text", "--no-newline"] if wl_paste else None
        elif os.environ.get("DISPLAY"):
            xclip = shutil.which("xclip")
            command = [xclip, "-selection", "clipboard", "-target", "UTF8_STRING", "-o"] if xclip else None
        else:
            command = None
        if command is None:
            return False, "Clipboard text is unavailable in this session."

        deadline = time.monotonic() + 2.0
        data = bytearray()
        try:
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
                try:
                    assert process.stdout is not None
                    with selectors.DefaultSelector() as selector:
                        selector.register(process.stdout, selectors.EVENT_READ)
                        while len(data) <= _CLIPBOARD_MAX_BYTES:
                            if not selector.select(max(0, deadline - time.monotonic())):
                                return False, "The clipboard did not respond."
                            chunk = os.read(process.stdout.fileno(), _CLIPBOARD_MAX_BYTES + 1 - len(data))
                            if not chunk:
                                break
                            data.extend(chunk)
                    if len(data) > _CLIPBOARD_MAX_BYTES:
                        return False, "The clipboard text is too long."
                    if process.wait(timeout=max(0, deadline - time.monotonic())):
                        return False, "The clipboard has no readable text."
                finally:
                    if process.poll() is None:
                        process.kill()
        except subprocess.TimeoutExpired:
            return False, "The clipboard did not respond."
        except OSError:
            return False, "Could not read the clipboard."

        try:
            text = data.decode("utf-8").strip()
        except UnicodeDecodeError:
            return False, "The clipboard has no readable text."
        if not format_clipboard_readout(text):
            return False, "The clipboard has no readable text."
        return True, text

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

    def paste_at_end(self) -> bool:
        """Move to the end of the focused document and paste a prepared clipboard."""
        with self._lock:
            ui = self._get_uinput()
            if not ui or not ecodes:
                return False
            control = ecodes.KEY_LEFTCTRL
            key = ecodes.KEY_END
            try:
                ui.write(ecodes.EV_KEY, control, 1)
                for key in (ecodes.KEY_END, ecodes.KEY_V):
                    ui.write(ecodes.EV_KEY, key, 1)
                    ui.syn()
                    time.sleep(0.015)
                    ui.write(ecodes.EV_KEY, key, 0)
                    ui.syn()
                return True
            except OSError:
                return False
            finally:
                try:
                    ui.write(ecodes.EV_KEY, key, 0)
                    ui.write(ecodes.EV_KEY, control, 0)
                    ui.syn()
                except OSError:
                    pass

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

    def _get_screen_bounds(self) -> tuple[int, int]:
        if self._screen_size:
            return self._screen_size
        try:
            from PyQt6.QtWidgets import QApplication

            app = QApplication.instance()
            screen = app.primaryScreen() if app else None
            if screen is not None:
                geom = screen.geometry()
                return max(1, int(geom.width())), max(1, int(geom.height()))
        except Exception:
            pass
        return (1920, 1080)

    def _get_pointer(self) -> Optional[Any]:
        """Lazily initialize absolute virtual pointer mapped to primary screen dimensions."""
        if not HAS_EVDEV or self._failed_pointer:
            return None
        if self._pointer is None:
            try:
                w, h = self._get_screen_bounds()
                caps = {
                    ecodes.EV_KEY: [ecodes.BTN_LEFT, ecodes.BTN_RIGHT],
                    ecodes.EV_ABS: [
                        (ecodes.ABS_X, AbsInfo(value=0, min=0, max=w, fuzz=0, flat=0, resolution=0)),
                        (ecodes.ABS_Y, AbsInfo(value=0, min=0, max=h, fuzz=0, flat=0, resolution=0)),
                    ],
                }
                self._pointer = evdev.UInput(caps, name="MiniAlexaVirtualPointer")
                logger.info("Initialized Mini Alexa virtual pointer (%dx%d).", w, h)
                time.sleep(0.05)
            except Exception as exc:
                self._failed_pointer = True
                logger.warning("Failed to initialize evdev virtual pointer: %s", exc)
                return None
        return self._pointer

    def _get_wheel(self) -> Optional[Any]:
        """Lazily initialize virtual scroll wheel mouse device."""
        if not HAS_EVDEV or self._failed_wheel:
            return None
        if self._wheel is None:
            try:
                caps = {
                    ecodes.EV_KEY: [ecodes.BTN_LEFT, ecodes.BTN_RIGHT],
                    ecodes.EV_REL: [ecodes.REL_X, ecodes.REL_Y, ecodes.REL_WHEEL],
                }
                self._wheel = evdev.UInput(caps, name="MiniAlexaVirtualWheel")
                time.sleep(0.05)
            except Exception as exc:
                self._failed_wheel = True
                logger.warning("Failed to initialize evdev virtual wheel: %s", exc)
                return None
        return self._wheel

    def click_at(self, x: int, y: int, button: str = "left", clicks: int = 1) -> bool:
        """Move virtual pointer to exact screen `(x, y)` and click safely."""
        with self._lock:
            ptr = self._get_pointer()
            if not ptr or not ecodes:
                logger.warning("Virtual pointer unavailable; cannot click at (%s, %s).", x, y)
                return False

            w, h = self._get_screen_bounds()
            tx = max(0, min(w - 1, int(x)))
            ty = max(0, min(h - 1, int(y)))
            btn_code = ecodes.BTN_RIGHT if button.lower() == "right" else ecodes.BTN_LEFT

            try:
                ptr.write(ecodes.EV_ABS, ecodes.ABS_X, tx)
                ptr.write(ecodes.EV_ABS, ecodes.ABS_Y, ty)
                ptr.syn()
                time.sleep(0.025)

                for _ in range(max(1, clicks)):
                    ptr.write(ecodes.EV_KEY, btn_code, 1)
                    ptr.syn()
                    time.sleep(0.02)
                    ptr.write(ecodes.EV_KEY, btn_code, 0)
                    ptr.syn()
                    if clicks > 1:
                        time.sleep(0.05)
                return True
            except Exception as exc:
                logger.error("Failed to click at (%d, %d): %s", tx, ty, exc)
                try:
                    ptr.write(ecodes.EV_KEY, btn_code, 0)
                    ptr.syn()
                except Exception:
                    pass
                return False

    def click_on_primary_screen(self, x: int, y: int) -> bool:
        """Click only where the absolute pointer's single-screen mapping is known."""
        if self._screen_size:
            width, height = self._screen_size
        else:
            from PyQt6.QtGui import QGuiApplication

            screens = QGuiApplication.screens()
            if len(screens) != 1:
                return False
            geometry = screens[0].geometry()
            if geometry.x() or geometry.y():
                return False
            width, height = geometry.width(), geometry.height()
        if not (0 <= x < width and 0 <= y < height):
            return False
        return self.click_at(x, y)

    def scroll(self, direction: str = "down", steps: int = 5) -> bool:
        """Scroll up or down via virtual mouse wheel events."""
        with self._lock:
            wh = self._get_wheel()
            if not wh or not ecodes:
                return False

            delta = abs(int(steps)) if direction.lower() == "up" else -abs(int(steps))
            if delta == 0:
                return False
            try:
                wh.write(ecodes.EV_REL, ecodes.REL_WHEEL, delta)
                wh.syn()
                return True
            except Exception as exc:
                logger.error("Failed to scroll %s: %s", direction, exc)
                return False

    def close(self) -> None:
        """Cleanly close and destroy all virtual input devices."""
        with self._lock:
            for attr in ("_uinput", "_pointer", "_wheel"):
                dev = getattr(self, attr, None)
                if dev is not None:
                    try:
                        dev.close()
                    except Exception as exc:
                        logger.debug("Error closing virtual device %s: %s", attr, exc)
                    setattr(self, attr, None)
