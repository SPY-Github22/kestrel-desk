"""Desktop delivery worker for persistent reminders."""

from __future__ import annotations

from datetime import datetime, tzinfo
import logging
import os
import threading
import time
from typing import Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from src.core.memory_store import MemoryStore
from src.core.reminder_schedule import ReminderSchedule, parse_reminder_time as parse_reminder_time

logger = logging.getLogger(__name__)
_CATCH_UP = 86400


def local_timezone() -> tzinfo:
    zone = os.environ.get("TZ", "").lstrip(":")
    try:
        if zone and not zone.startswith("/"):
            return ZoneInfo(zone)
        with open(zone or "/etc/localtime", "rb") as data:
            return ZoneInfo.from_file(data)
    except (OSError, ValueError, ZoneInfoNotFoundError):
        return datetime.now().astimezone().tzinfo


class ReminderManager(ReminderSchedule):
    def __init__(
        self, store: MemoryStore, on_due: Callable[[str], None] | None = None, *,
        clock: Callable[[], float] = time.time, timezone: tzinfo | None = None,
    ) -> None:
        super().__init__(store, timezone=timezone or local_timezone(), clock=clock)
        self._on_due = on_due
        self._stopped = threading.Event()
        self._thread: threading.Thread | None = None

    def check_due(self, *, startup: bool = False) -> None:
        now = self._clock()
        due = self._store.claim_due_reminders(now)
        labels = [entry.label for entry in due if not startup or now - entry.due_at <= _CATCH_UP]
        if labels and self._on_due:
            lead = "Missed reminders" if startup else ("Reminder" if len(labels) == 1 else "Reminders")
            self._on_due(f"{lead}. {'. '.join(labels)}.")

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stopped.clear()

        def run() -> None:
            startup = True
            while not self._stopped.is_set():
                try:
                    self.check_due(startup=startup)
                    startup = False
                except Exception:
                    logger.exception("Could not check local reminders")
                if self._stopped.wait(1.0):
                    break

        self._thread = threading.Thread(target=run, name="MiniAlexaReminders", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopped.set()
        if self._thread:
            self._thread.join()
            self._thread = None
