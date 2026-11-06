"""System Tray and Lockscreen State Monitoring for Mini Alexa.

Provides:
1. MiniAlexaTrayIcon: StatusNotifierItem system tray icon in the desktop top panel.
2. LockscreenMonitor: Monitors FreeDesktop / KDE ScreenSaver D-Bus signals to
   show the floating overlay only when the screen is locked.
"""

from __future__ import annotations

import logging
import os
from typing import Callable, Optional

from PyQt6.QtCore import QObject, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QAction, QIcon
from PyQt6.QtDBus import QDBusConnection, QDBusInterface
from PyQt6.QtWidgets import QMenu, QSystemTrayIcon

from src.circle_widget import CircleState

logger = logging.getLogger(__name__)


class LockscreenMonitor(QObject):
    """Monitors org.freedesktop.ScreenSaver D-Bus to track lockscreen state."""

    lock_state_changed = pyqtSignal(bool)  # Emits True when locked, False when unlocked

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._is_locked = False
        self._bus = QDBusConnection.sessionBus()
        self._setup_dbus_listener()
        self._check_initial_state()

    @property
    def is_locked(self) -> bool:
        """Return True if screen is currently locked."""
        return self._is_locked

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
        """Query current lock state from ScreenSaver D-Bus interface."""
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
                    self._is_locked = args[0]
                    logger.info("Initial lockscreen state: %s", self._is_locked)
        except Exception as exc:
            logger.debug("Failed to query initial ScreenSaver state: %s", exc)

    @pyqtSlot(bool)
    def _on_active_changed(self, active: bool) -> None:
        """Triggered whenever the desktop is locked or unlocked."""
        logger.info("ScreenSaver lock state changed: locked=%s", active)
        self._is_locked = active
        self.lock_state_changed.emit(active)


class MiniAlexaTrayIcon(QSystemTrayIcon):
    """System tray icon living in the desktop's top panel."""

    def __init__(
        self,
        icon_path: str,
        on_toggle_overlay: Optional[Callable[[], None]] = None,
        on_open_spotify: Optional[Callable[[], None]] = None,
        on_quit: Optional[Callable[[], None]] = None,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.icon_path = icon_path
        self._on_toggle_overlay = on_toggle_overlay
        self._on_open_spotify = on_open_spotify
        self._on_quit = on_quit

        if os.path.exists(icon_path):
            self.setIcon(QIcon(icon_path))
        self.setToolTip("Mini Alexa - Ready (Say 'Alexa')")

        self._build_menu()

    def _build_menu(self) -> None:
        """Create the context menu accessible by right-clicking the top panel icon."""
        menu = QMenu()

        # Title / status item
        self.action_title = QAction("Mini Alexa Voice Assistant", menu)
        self.action_title.setEnabled(False)
        menu.addAction(self.action_title)

        self.action_state = QAction("Status: Ready (Say 'Alexa')", menu)
        self.action_state.setEnabled(False)
        menu.addAction(self.action_state)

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

        action_quit = QAction("Exit Mini Alexa", menu)
        if self._on_quit:
            action_quit.triggered.connect(self._on_quit)
        menu.addAction(action_quit)

        self.setContextMenu(menu)

    def update_state(self, state: CircleState) -> None:
        """Update the tooltip and status item according to voice engine state."""
        state_names = {
            CircleState.IDLE: "Ready (Say 'Alexa')",
            CircleState.LISTENING: "Listening...",
            CircleState.PROCESSING: "Processing command...",
            CircleState.RESPONDING: "Responding...",
        }
        status_text = state_names.get(state, "Active")
        self.action_state.setText(f"Status: {status_text}")
        self.setToolTip(f"Mini Alexa - {status_text}")

    def show_message(self, title: str, message: str, msec: int = 4000) -> None:
        """Display a system notification balloon from the top panel tray icon."""
        self.showMessage(title, message, QSystemTrayIcon.MessageIcon.Information, msec)
