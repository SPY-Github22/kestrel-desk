"""System Tray and Lockscreen State Monitoring for Mini Alexa.

Provides:
1. MiniAlexaTrayIcon: StatusNotifierItem system tray icon in the desktop top panel.
2. LockscreenMonitor: Monitors FreeDesktop / KDE ScreenSaver D-Bus signals to
   show the floating overlay only when the screen is locked.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from typing import Callable, Optional

from PyQt6.QtCore import QObject, QThread, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QAction, QIcon
try:
    from PyQt6.QtDBus import QDBusConnection, QDBusInterface
except ImportError:  # Windows builds may omit QtDBus
    QDBusConnection = None  # type: ignore[assignment]
    QDBusInterface = None  # type: ignore[assignment]
from PyQt6.QtWidgets import QMenu, QSystemTrayIcon

from src.ui.circle_widget import CircleState

logger = logging.getLogger(__name__)


class LockscreenMonitor(QObject):
    """Monitors FreeDesktop ScreenSaver D-Bus and Quickshell lockscreen state."""

    lock_state_changed = pyqtSignal(bool)  # Emits True when locked, False when unlocked

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._is_locked = False
        self._dbus_locked = False
        self._bus = QDBusConnection.sessionBus() if (sys.platform != "win32" and QDBusConnection is not None) else None
        if self._bus is not None:
            self._setup_dbus_listener()
            self._check_initial_state()

        # Lockscreen monitor timer (Quickshell on Linux, OpenInputDesktop on Windows)
        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._check_lock_state)
        self._poll_timer.start(400)

    @property
    def is_locked(self) -> bool:
        """Return True if screen is currently locked."""
        return self._is_locked

    def _is_windows_locked(self) -> bool:
        """Return True if the Windows workstation desktop is locked."""
        if sys.platform != "win32":
            return False
        try:
            import ctypes

            hdesk = ctypes.windll.user32.OpenInputDesktop(0, False, 0)
            if not hdesk:
                return True
            ctypes.windll.user32.CloseDesktop(hdesk)
            return False
        except Exception:
            return False

    def _is_quickshell_running(self) -> bool:
        """Check if Quickshell lockscreen process is currently running."""
        if sys.platform == "win32":
            return False
        try:
            res = subprocess.run(
                ["pgrep", "-f", r"^(?:.*/)?quickshell\b.*lock"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return res.returncode == 0
        except Exception:
            return False

    def _check_lock_state(self) -> None:
        """Evaluate composite lock state (ScreenSaver D-Bus + Quickshell, or Win32)."""
        if sys.platform == "win32":
            composite_locked = self._is_windows_locked()
            qs_locked = False
        else:
            qs_locked = self._is_quickshell_running()
            composite_locked = self._dbus_locked or qs_locked
        if composite_locked != self._is_locked:
            self._is_locked = composite_locked
            logger.info("Lock state updated: locked=%s (quickshell=%s, dbus=%s)", self._is_locked, qs_locked, self._dbus_locked)
            self.lock_state_changed.emit(self._is_locked)

    def _setup_dbus_listener(self) -> None:
        """Connect to ScreenSaver ActiveChanged D-Bus signal."""
        try:
            connected = self._bus.connect(
                "org.freedesktop.ScreenSaver",
                "/ScreenSaver",
                "org.freedesktop.ScreenSaver",
                "ActiveChanged",
                self._on_active_changed,
            )
            if connected:
                logger.info("Successfully connected to ScreenSaver ActiveChanged signal.")
            else:
                logger.warning("Failed to connect to ScreenSaver ActiveChanged signal.")
        except Exception as exc:
            logger.error("Error setting up ScreenSaver D-Bus listener: %s", exc)

    def _check_initial_state(self) -> None:
        """Query initial lock state from ScreenSaver D-Bus interface and Quickshell."""
        try:
            iface = QDBusInterface(
                "org.freedesktop.ScreenSaver",
                "/ScreenSaver",
                "org.freedesktop.ScreenSaver",
                self._bus,
            )
            if iface.isValid():
                reply = iface.call("GetActive")
                args = reply.arguments()
                if args and isinstance(args[0], bool):
                    self._dbus_locked = args[0]
        except Exception as exc:
            logger.debug("Failed to query initial ScreenSaver state: %s", exc)

        qs_locked = self._is_quickshell_running()
        self._is_locked = self._dbus_locked or qs_locked
        logger.info("Initial lockscreen state: %s (quickshell=%s)", self._is_locked, qs_locked)

    @pyqtSlot(bool)
    def _on_active_changed(self, active: bool) -> None:
        """Triggered whenever the desktop is locked or unlocked via D-Bus."""
        self._dbus_locked = active
        self._check_lock_state()


class MiniAlexaTrayIcon(QSystemTrayIcon):
    """System tray icon living in the desktop's top panel with wake-word toggle."""

    _message_requested = pyqtSignal(str, str, int)

    def __init__(
        self,
        icon_path: str,
        muted_icon_path: Optional[str] = None,
        on_toggle_wake_word: Optional[Callable[[bool], None]] = None,
        on_toggle_overlay: Optional[Callable[[], None]] = None,
        on_open_spotify: Optional[Callable[[], None]] = None,
        on_quit: Optional[Callable[[], None]] = None,
        wake_word: str = "hey kestrel",
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.icon_path = icon_path
        self._wake_label = self._format_wake_label(wake_word)
        if muted_icon_path:
            self.muted_icon_path = muted_icon_path
        else:
            cand = os.path.join(os.path.dirname(icon_path), "alexa_muted.png")
            self.muted_icon_path = cand if os.path.exists(cand) else None

        self._on_toggle_wake_word = on_toggle_wake_word
        self._on_toggle_overlay = on_toggle_overlay
        self._on_open_spotify = on_open_spotify
        self._on_quit = on_quit
        self._wake_word_enabled = True

        if os.path.exists(icon_path):
            self.setIcon(QIcon(icon_path))
        self.setToolTip(f"Kestrel Desk - Ready (Say '{self._wake_label}')")

        self._build_menu()
        self.activated.connect(self._on_tray_activated)
        self._message_requested.connect(self._show_message_on_thread)

    @staticmethod
    def _format_wake_label(wake_word: str) -> str:
        words = (wake_word or "hey kestrel").strip().split()
        return " ".join(w.capitalize() for w in words) or "Hey Kestrel"

    def set_wake_word(self, wake_word: str) -> None:
        """Update displayed wake word across tray tooltip and menu items."""
        self._wake_label = self._format_wake_label(wake_word)
        self.action_toggle_wake.setText(f"Wake Word Detection ('{self._wake_label}')")
        if self._wake_word_enabled:
            self.action_state.setText(f"Status: Ready (Say '{self._wake_label}')")
            self.setToolTip(f"Kestrel Desk - Ready (Say '{self._wake_label}')")

    def _build_menu(self) -> None:
        """Create the context menu accessible by right-clicking the top panel icon."""
        menu = QMenu()

        # Title / header item
        self.action_title = QAction("Kestrel Desk Voice Assistant", menu)
        self.action_title.setEnabled(False)
        menu.addAction(self.action_title)

        self.action_state = QAction(f"Status: Ready (Say '{self._wake_label}')", menu)
        self.action_state.setEnabled(False)
        menu.addAction(self.action_state)

        menu.addSeparator()

        # Wake Word Detection ON/OFF Checkable Action
        self.action_toggle_wake = QAction(f"Wake Word Detection ('{self._wake_label}')", menu)
        self.action_toggle_wake.setCheckable(True)
        self.action_toggle_wake.setChecked(True)
        self.action_toggle_wake.triggered.connect(self._handle_menu_wake_toggle)
        menu.addAction(self.action_toggle_wake)

        menu.addSeparator()

        if self._on_toggle_overlay:
            action_overlay = QAction("Toggle Overlay Preview", menu)
            action_overlay.triggered.connect(self._on_toggle_overlay)
            menu.addAction(action_overlay)

        if self._on_open_spotify:
            action_spotify = QAction("Open Spotify", menu)
            action_spotify.triggered.connect(self._on_open_spotify)
            menu.addAction(action_spotify)

        menu.addSeparator()

        action_quit = QAction("Exit Kestrel Desk", menu)
        if self._on_quit:
            action_quit.triggered.connect(self._on_quit)
        menu.addAction(action_quit)

        self.setContextMenu(menu)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        """Handle mouse clicks on the top panel system tray icon."""
        # Only single-click (Trigger) toggles wake word detection.
        # We explicitly ignore DoubleClick so rapid clicks do not flip the state twice.
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            new_state = not self._wake_word_enabled
            self.set_wake_word_enabled(new_state)
            if self._on_toggle_wake_word:
                self._on_toggle_wake_word(new_state)

    def add_link_actions(
        self, pair: Callable[[], None], pause: Callable[[bool], None], is_paused: Callable[[], bool],
    ) -> None:
        menu = self.contextMenu()
        before = menu.actions()[-1]
        pair_action = QAction("Link Phone…", menu)
        pause_action = QAction("Pause Link", menu)
        pair_action.triggered.connect(pair)
        pause_action.triggered.connect(lambda: pause(not is_paused()))

        def refresh() -> None:
            paused = is_paused()
            pause_action.setText("Resume Link" if paused else "Pause Link")
            pair_action.setEnabled(not paused)

        menu.insertAction(before, pair_action)
        menu.insertAction(before, pause_action)
        menu.insertSeparator(before)
        menu.aboutToShow.connect(refresh)

    def _handle_menu_wake_toggle(self, checked: bool) -> None:
        """Handle toggling wake word from context menu."""
        self.set_wake_word_enabled(checked)
        if self._on_toggle_wake_word:
            self._on_toggle_wake_word(checked)

    def set_wake_word_enabled(self, enabled: bool) -> None:
        """Update UI and state when wake-word spotting is enabled or paused."""
        self._wake_word_enabled = enabled
        self.action_toggle_wake.setChecked(enabled)
        if enabled:
            if self.icon_path and os.path.exists(self.icon_path):
                self.setIcon(QIcon(self.icon_path))
            self.action_state.setText(f"Status: Ready (Say '{self._wake_label}')")
            self.setToolTip(f"Kestrel Desk - Ready (Say '{self._wake_label}')")
        else:
            muted_icon = self.muted_icon_path if (self.muted_icon_path and os.path.exists(self.muted_icon_path)) else self.icon_path
            if muted_icon and os.path.exists(muted_icon):
                self.setIcon(QIcon(muted_icon))
            self.action_state.setText("Status: Paused (Wake Word OFF)")
            self.setToolTip(f"Kestrel Desk - Paused (Click icon to enable '{self._wake_label}')")

    def update_state(self, state: CircleState) -> None:
        """Update the tooltip and status item according to voice engine state."""
        if not self._wake_word_enabled:
            self.action_state.setText("Status: Paused (Wake Word OFF)")
            self.setToolTip("Kestrel Desk - Paused (Click to Resume)")
            return

        state_names = {
            CircleState.IDLE: f"Ready (Say '{self._wake_label}')",
            CircleState.LISTENING: "Listening...",
            CircleState.PROCESSING: "Processing command...",
            CircleState.RESPONDING: "Responding...",
        }
        status_text = state_names.get(state, "Active")
        self.action_state.setText(f"Status: {status_text}")
        self.setToolTip(f"Kestrel Desk - {status_text}")

    def show_message(self, title: str, message: str, msec: int = 4000) -> None:
        """Display a system notification balloon from the top panel tray icon."""
        if QThread.currentThread() != self.thread():
            self._message_requested.emit(title, message, msec)
            return
        self._show_message_on_thread(title, message, msec)

    @pyqtSlot(str, str, int)
    def _show_message_on_thread(self, title: str, message: str, msec: int) -> None:
        self.showMessage(title, message, QSystemTrayIcon.MessageIcon.Information, msec)
