from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from src.core.memory_store import MemoryStore
from src.desktop.reminder_manager import ReminderManager, parse_reminder_time


ZONE = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 14, 18, 0, tzinfo=ZONE)


@pytest.mark.parametrize(("phrase", "day", "hour", "minute"), [
    ("in 20 minutes", 14, 18, 20),
    ("in 2 hours", 14, 20, 0),
    ("at 7 pm", 14, 19, 0),
    ("at 17:30", 15, 17, 30),
    ("at 12 am", 15, 0, 0),
    ("tomorrow at 9 am", 15, 9, 0),
    ("on monday at 10 am", 21, 10, 0),
])
def test_reminder_time(phrase, day, hour, minute):
    assert parse_reminder_time(phrase, NOW) == datetime(2026, 12, day, hour, minute, tzinfo=ZONE).timestamp()


@pytest.mark.parametrize("phrase", [
    "at 24:00", "at 17:60", "at 0 pm", "today at 5 pm", "yesterday at 5 pm",
    "in -2 hours", "in 1.5 hours", "in zero minutes", "in 99999999 hours", "in some twenty minutes",
])
def test_invalid_reminder_times(phrase):
    with pytest.raises(ValueError):
        parse_reminder_time(phrase, NOW)


def test_dst_gap_and_ambiguous_hour():
    zone = ZoneInfo("America/New_York")
    with pytest.raises(ValueError, match="clocks change"):
        parse_reminder_time("at 2:30", datetime(2026, 3, 8, 0, tzinfo=zone))
    now = datetime(2026, 11, 1, 1, 45, tzinfo=zone)
    assert parse_reminder_time("at 1:30", now) == datetime(2026, 11, 1, 1, 30, tzinfo=zone, fold=1).timestamp()


def test_reminder_match_prefers_exact_label_then_returns_fuzzy_candidates():
    store = MemoryStore(":memory:")
    try:
        manager = ReminderManager(store, clock=NOW.timestamp, timezone=ZONE)
        assert manager.schedule("tomorrow at 9 am to call Mom")[0]
        exact, matches = manager.cancellation_matches("call")
        assert not exact and len(matches) == 1
        assert manager.cancellation_label(matches[0]) == "tomorrow's 9:00 AM reminder to call Mom"
        assert manager.schedule("tomorrow at 5 pm to call Mom")[0]
        exact, matches = manager.cancellation_matches("call Mom")
        assert exact and len(matches) == 2
        assert [label for label, _ in manager.cancellation_choices(matches)] == ["9:00 AM reminder", "5:00 PM reminder"]
        assert manager.cancellation_matches("#2")[1] == (matches[1],)
    finally:
        store.close()


def test_reminder_restart_catch_up_and_cancel(tmp_path):
    db = str(tmp_path / "memory.db")
    store = MemoryStore(db)
    stamp = NOW.timestamp()
    manager = ReminderManager(store, clock=lambda: stamp, timezone=ZONE)
    assert manager.schedule("in 1 minute to check the build")[0]
    assert manager.schedule("in 2 minutes to call Mom")[0]
    assert manager.schedule("at 5 pm to Submit Report")[1].startswith("Reminder 3 set for Tuesday")
    store.add_reminder("old", stamp - 90000, created_at=stamp - 90100)
    assert manager.cancel("Submit Report")[0]
    store.close()

    store = MemoryStore(db)
    messages = []
    manager = ReminderManager(store, messages.append, clock=lambda: stamp + 180, timezone=ZONE)
    manager.check_due(startup=True)
    manager.check_due()
    assert messages == ["Missed reminders. check the build. call Mom."]
    assert manager.list_pending() == (True, "You have no pending reminders.")
    store.close()


def test_duplicate_reminders_require_id_and_active_limit(tmp_path):
    store = MemoryStore(str(tmp_path / "memory.db"))
    manager = ReminderManager(store, clock=NOW.timestamp, timezone=ZONE)
    for _ in range(50):
        assert manager.schedule("in 2 hours to check the build")[0]
    assert manager.schedule("in 3 hours to eat")[0] is False
    assert manager.cancel("check the build")[0] is False
    assert manager.cancel("#2")[0] is True
    assert manager.schedule("in 3 hours to eat")[0] is True
    store.close()
