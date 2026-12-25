"""Shared deterministic reminder scheduling and selection."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta, tzinfo
from difflib import SequenceMatcher
import re
import time

from src.core.memory_store import MemoryStore, ReminderEntry
from src.core.phrase_matcher import parse_duration_seconds

_HORIZON = 30 * 86400
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_DAY_TOKEN = rf"(?:today(?:'s)?|tomorrow|(?:on )?(?:{'|'.join(_WEEKDAYS)}))"
_CLOCK = re.compile(
    rf"(?:(?:at|for)\s+)?(?:({_DAY_TOKEN})\s+)?"
    r"(?:(?:at|for)\s+)?(?:([0-9]{1,2})(?:(?::|\.| )([0-9]{2}))?|([0-9]{2})([0-9]{2}))\s*([ap]\.?\s*m\.?)?"
    rf"(?:\s+({_DAY_TOKEN}))?"
)
_RELATIVE = re.compile(
    r"(?:(?:[0-9]{1,8}|a|an|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|"
    r"(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)(?:[ -](?:one|two|three|four|five|six|seven|eight|nine))?)"
    r"\s*(?:seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)"
    r"|half (?:an )?hour|quarter (?:of an )?hour)"
)


def parse_reminder_time(text: str, now: datetime) -> float:
    """Resolve elapsed durations or local calendar times to epoch seconds."""
    text = " ".join(text.casefold().split())
    if text.startswith("in "):
        parts = re.split(r"\s+and\s+", text[3:])
        durations = [
            parse_duration_seconds(part) if _RELATIVE.fullmatch(part) else None for part in parts
        ]
        if not all(durations):
            raise ValueError("Give me a duration such as in 20 minutes or in 2 hours.")
        due = now.timestamp() + sum(durations)
    else:
        match = _CLOCK.fullmatch(text)
        if not match:
            raise ValueError("Give me a time such as at 5 pm, at 17:30, or tomorrow at 9 am.")
        day_prefix, hour_text, minute_text, compact_hour, compact_minute, period, day_suffix = match.groups()
        day = day_prefix or day_suffix
        if day_prefix and day_suffix:
            raise ValueError("Specify the reminder day once.")
        if day == "today's":
            day = "today"
        if compact_hour is not None:
            hour, minute = int(compact_hour), int(compact_minute)
        else:
            hour, minute = int(hour_text), int(minute_text or "0")
        redundant_pm = bool(period and period.startswith("p") and 13 <= hour <= 23)
        if minute >= 60 or (period and not redundant_pm and not 1 <= hour <= 12) or (not period and hour >= 24):
            raise ValueError("That clock time is invalid.")
        if period and not redundant_pm:
            hour = hour % 12 + (12 if period.startswith("p") else 0)
        days = 0
        weekday = day.removeprefix("on ") if day else ""
        if day == "tomorrow":
            days = 1
        elif weekday in _WEEKDAYS:
            days = (_WEEKDAYS.index(weekday) - now.weekday()) % 7
        date = now.date() + timedelta(days=days)
        due = _resolve_wall_time(date, hour, minute, now)
        if due is None and day != "today":
            date += timedelta(days=7 if weekday in _WEEKDAYS else 1)
            due = _resolve_wall_time(date, hour, minute, now)
        if due is None:
            raise ValueError("That time has already passed today.")
    if due - now.timestamp() > _HORIZON:
        raise ValueError("Reminders can be scheduled up to 30 days ahead.")
    return due


def _resolve_wall_time(day: date, hour: int, minute: int, now: datetime) -> float | None:
    wall = datetime.combine(day, datetime.min.time()).replace(hour=hour, minute=minute)
    times = {wall.replace(tzinfo=now.tzinfo, fold=fold).timestamp() for fold in (0, 1)}
    valid = [stamp for stamp in times if datetime.fromtimestamp(stamp, now.tzinfo).replace(tzinfo=None) == wall]
    if not valid:
        raise ValueError("That local time does not exist because the clocks change then.")
    return min((stamp for stamp in valid if stamp > now.timestamp()), default=None)


def parse_reminder_schedule(request: str, now: datetime) -> tuple[str, float]:
    cleaned = re.sub(r"^\s*for\s+me\b\s*", "", request.strip(), flags=re.IGNORECASE)
    match = re.fullmatch(
        r"(.+?)\s+(?:to|saying(?:\s+that)?|that\s+says?)\s+(.+)",
        cleaned,
        re.DOTALL | re.IGNORECASE,
    )
    if not match:
        raise ValueError("Say when and what to remember, for example remind me in 20 minutes to check the build.")
    when, label = match.groups()
    when = re.sub(r"^\s*for\s+(?=[0-9]|today|tomorrow|at\b|in\b)", "", when, flags=re.IGNORECASE)
    label = " ".join(label.split()).rstrip(".?!")
    if not label or len(label) > 240:
        raise ValueError("Use a reminder label between 1 and 240 characters.")
    return label, parse_reminder_time(when, now)


def _clock_label(due: datetime) -> str:
    period = "AM" if due.hour < 12 else "PM"
    return f"{due.hour % 12 or 12}:{due.minute:02d} {period}"


def format_reminder_time(stamp: float, timezone: tzinfo) -> str:
    due = datetime.fromtimestamp(stamp, timezone)
    return f"{due:%A, %B} {due.day} at {_clock_label(due)} {due:%Z}".strip()


class ReminderSchedule:
    """A reminder repository with deterministic time and label handling."""

    def __init__(self, store: MemoryStore, *, timezone: tzinfo, clock: Callable[[], float] = time.time):
        self._store = store
        self._clock = clock
        self._timezone = timezone

    def _format(self, stamp: float) -> str:
        return format_reminder_time(stamp, self._timezone)

    def schedule(
        self, request: str, *, on_added: Callable[[int], None] | None = None,
        remote_operation: tuple[str, str] | None = None,
    ) -> tuple[bool, str]:
        now = self._clock()
        operation = (*remote_operation, request) if remote_operation else None
        try:
            if operation and (prior := self._store.linked_reminder(*operation)) is not None:
                return True, f"Reminder {prior.id} set for {self._format(prior.due_at)} to {prior.label}."
            label, due = parse_reminder_schedule(request, datetime.fromtimestamp(now, self._timezone))
            entry = self._store.add_reminder(label, due, created_at=now, link_operation=operation)
        except ValueError as exc:
            return False, str(exc)
        if entry is None:
            return False, "You have 50 pending reminders. Cancel one before adding another."
        if on_added:
            on_added(entry.id)
        return True, f"Reminder {entry.id} set for {self._format(due)} to {entry.label}."

    def list_pending(self) -> tuple[bool, str]:
        entries = self._store.list_pending_reminders()
        if not entries:
            return True, "You have no pending reminders."
        return True, "\n".join(f"Reminder {entry.id}. {entry.label} on {self._format(entry.due_at)}." for entry in entries)

    def cancel(self, target: str) -> tuple[bool, str]:
        return self._store.cancel_reminder(target)

    def cancellation_matches(self, target: str) -> tuple[bool, tuple[ReminderEntry, ...]]:
        """Prefer exact matches and offer nearby labels for confirmation."""
        query = " ".join(target.casefold().split()).rstrip(".?!")
        if not query:
            return False, ()
        entries = self._store.list_pending_reminders()
        if re.fullmatch(r"#?[0-9]+", query):
            key = query.lstrip("#").lstrip("0")
            return True, tuple(entry for entry in entries if str(entry.id) == key)
        exact = tuple(entry for entry in entries if entry.label.casefold().rstrip(".?!") == query)
        if exact:
            return True, exact

        words = set(re.findall(r"\w+", query))
        if len(query) < 2:
            return False, ()
        approximate = []
        for entry in entries:
            label = " ".join(re.findall(r"\w+", entry.label.casefold()))
            if words and (words <= set(label.split()) or SequenceMatcher(None, query, label).ratio() >= 0.72):
                approximate.append(entry)
        return False, tuple(approximate)

    def cancellation_label(self, entry: ReminderEntry) -> str:
        due = datetime.fromtimestamp(entry.due_at, self._timezone)
        today = datetime.fromtimestamp(self._clock(), self._timezone).date()
        if due.date() == today:
            day = "today's"
        elif due.date() == today + timedelta(days=1):
            day = "tomorrow's"
        else:
            day = f"{due:%A, %B} {due.day}" + "'s"
        return f"{day} {_clock_label(due)} reminder to {entry.label}"

    def cancellation_choices(self, entries: tuple[ReminderEntry, ...]) -> list[tuple[str, tuple[str, ...]]]:
        dates = [datetime.fromtimestamp(entry.due_at, self._timezone) for entry in entries]
        same_day = len({due.date() for due in dates}) == 1
        same_label = len({entry.label.casefold() for entry in entries}) == 1
        labels = []
        for entry, due in zip(entries, dates):
            clock = _clock_label(due)
            display = f"{clock} reminder" if same_day else f"{due:%A, %B} {due.day} at {clock}" + " reminder"
            if not same_label:
                display += f" to {entry.label}"
            labels.append((display, (display, clock, f"{clock} reminder", f"reminder {entry.id}", entry.label)))
        return [
            (f"{display}, number {entry.id}" if sum(other == display for other, _ in labels) > 1 else display, aliases)
            for entry, (display, aliases) in zip(entries, labels)
        ]
