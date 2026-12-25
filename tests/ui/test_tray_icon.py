"""Unit tests for MiniAlexaTrayIcon and LockscreenMonitor."""

import threading
from unittest.mock import MagicMock, patch
import pytest
from PyQt6.QtCore import QThread
from PyQt6.QtWidgets import QApplication, QSystemTrayIcon

from src.ui.circle_widget import CircleState
from src.ui.tray_icon import LockscreenMonitor, MiniAlexaTrayIcon


@pytest.fixture(scope="session")
def qapp():
    """Create a headless offscreen QApplication instance for testing."""
    app = QApplication.instance()
    if app is None:
        app = QApplication(["pytest", "-platform", "offscreen"])
    return app


def test_lockscreen_monitor_signals(qapp):
    with patch("src.ui.tray_icon.QDBusConnection.sessionBus") as mock_bus_func, \
         patch("src.ui.tray_icon.QDBusInterface") as mock_iface_class, \
         patch.object(LockscreenMonitor, "_is_quickshell_running", return_value=False):
        mock_bus = MagicMock()
        mock_bus_func.return_value = mock_bus

        mock_iface = MagicMock()
        mock_iface.isValid.return_value = True
        mock_reply = MagicMock()
        mock_reply.arguments.return_value = [False]
        mock_iface.call.return_value = mock_reply
        mock_iface_class.return_value = mock_iface

        monitor = LockscreenMonitor()
        assert monitor.is_locked is False

        # Test signal emission
        emitted_states = []
        monitor.lock_state_changed.connect(lambda locked: emitted_states.append(locked))

        monitor._on_active_changed(True)
        assert monitor.is_locked is True
        assert emitted_states == [True]

        monitor._on_active_changed(False)
        assert monitor.is_locked is False
        assert emitted_states == [True, False]

        # Test Quickshell lock detection
        with patch.object(monitor, "_is_quickshell_running", return_value=True):
            monitor._check_lock_state()
            assert monitor.is_locked is True
            assert emitted_states == [True, False, True]

        with patch.object(monitor, "_is_quickshell_running", return_value=False):
            monitor._check_lock_state()
            assert monitor.is_locked is False
            assert emitted_states == [True, False, True, False]


def test_tray_icon_menu_and_states(qapp, tmp_path):
    dummy_icon = str(tmp_path / "alexa.png")
    with open(dummy_icon, "wb") as f:
        f.write(b"")

    toggle_called = False
    def on_toggle():
        nonlocal toggle_called
        toggle_called = True

    tray = MiniAlexaTrayIcon(
        icon_path=dummy_icon,
        on_toggle_overlay=on_toggle,
        on_open_spotify=lambda: None,
        on_quit=lambda: None,
    )

    assert tray.toolTip() == "Kestrel Desk - Ready (Say 'Hey Kestrel')"
    tray.set_wake_word("alexa")
    assert tray.toolTip() == "Kestrel Desk - Ready (Say 'Alexa')"

    # Test state updates
    tray.update_state(CircleState.LISTENING)
    assert "Listening" in tray.toolTip()
    assert "Listening" in tray.action_state.text()

    tray.update_state(CircleState.RESPONDING)
    assert "Responding" in tray.toolTip()
    assert "Responding" in tray.action_state.text()

    tray.update_state(CircleState.IDLE)
    assert "Ready" in tray.toolTip()

    # Test wake word toggle
    toggled_states = []
    tray._on_toggle_wake_word = lambda st: toggled_states.append(st)

    # Disable
    tray.set_wake_word_enabled(False)
    assert tray._wake_word_enabled is False
    assert "Paused" in tray.toolTip()
    assert tray.action_toggle_wake.isChecked() is False

    # Simulate double-click (should be ignored to avoid race conditions)
    tray._on_tray_activated(tray.ActivationReason.DoubleClick)
    assert tray._wake_word_enabled is False
    assert len(toggled_states) == 0

    # Simulate activation single-click
    tray._on_tray_activated(tray.ActivationReason.Trigger)
    assert tray._wake_word_enabled is True
    assert "Ready" in tray.toolTip()
    assert toggled_states == [True]


def test_tray_show_message_marshals_to_qt_thread(qapp, tmp_path):
    dummy_icon = str(tmp_path / "icon.png")
    with open(dummy_icon, "wb") as f:
        f.write(b"")

    tray = MiniAlexaTrayIcon(icon_path=dummy_icon)
    observed_threads = []

    def fake_show_message(title, message, icon, msec):
        observed_threads.append((QThread.currentThread(), title, message, icon, msec))

    with patch.object(tray, "showMessage", side_effect=fake_show_message):
        worker = threading.Thread(target=lambda: tray.show_message("Kestrel Desk Reminder", "Hello", 8000))
        worker.start()
        worker.join(timeout=2)
        qapp.processEvents()

    assert observed_threads == [
        (tray.thread(), "Kestrel Desk Reminder", "Hello", QSystemTrayIcon.MessageIcon.Information, 8000)
    ]
