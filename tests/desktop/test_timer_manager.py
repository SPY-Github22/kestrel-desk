"""Unit tests for TimerManager background countdowns, status queries, and cancellation."""

import threading

from src.desktop.timer_manager import TimerManager, format_duration_speech


def test_format_duration_speech():
    assert format_duration_speech(1) == "1 second"
    assert format_duration_speech(90) == "1 minute and 30 seconds"
    assert format_duration_speech(3660) == "1 hour and 1 minute"


def test_set_status_and_cancel_timer():
    now_box = [100.0]
    mgr = TimerManager(clock=lambda: now_box[0])

    ok, msg, entry = mgr.set_timer(300, label="pasta")
    assert ok is True
    assert "5 minutes" in msg
    assert "pasta" in msg
    assert entry is not None

    now_box[0] = 165.0
    ok_st, msg_st = mgr.get_status()
    assert ok_st is True
    assert "3 minutes and 55 seconds left on pasta" in msg_st

    ok_c, msg_c = mgr.cancel_all()
    assert ok_c is True
    assert "cancelled" in msg_c.lower()

    ok_empty, msg_empty = mgr.get_status()
    assert ok_empty is False
    assert "no active timers" in msg_empty.lower()


def test_timer_fires_callback_on_expiry():
    fired_event = threading.Event()
    fired_labels = []

    def on_expire(entry):
        fired_labels.append(entry.label)
        fired_event.set()

    mgr = TimerManager(on_timer_expired=on_expire)
    ok, _, _ = mgr.set_timer(1, label="tea")
    # Wait up to 1.8s cleanly via OS Event (for unit test real firing)
    assert ok is True
    assert fired_event.wait(timeout=2.0) is True
    assert fired_labels == ["tea"]


def test_timer_rejects_overflow_invalid_and_excessive_durations():
    mgr = TimerManager()

    for bad in (0, -10, False, float("nan"), float("inf"), 9223372036854775807, 8 * 24 * 3600):
        ok, _, entry = mgr.set_timer(bad)  # type: ignore[arg-type]
        assert ok is False
        assert entry is None

    ok_active, _ = mgr.get_status()
    assert ok_active is False

    # Boundary: 7 days exactly is allowed and can be cleanly cancelled
    ok_max, _, entry_max = mgr.set_timer(7 * 24 * 3600, label="  weekly  check  ")
    assert ok_max is True
    assert entry_max is not None and entry_max.label == "weekly check"
    mgr.stop()
