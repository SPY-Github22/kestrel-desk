"""Non-blocking Background Countdown Timers & Reminders for Mini Alexa."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional


@dataclass
class TimerEntry:
    """Active scheduled countdown timer or reminder."""

    timer_id: int
    duration_sec: int
    label: Optional[str]
    created_at: float
    expires_at: float
    timer_obj: Optional[threading.Timer] = None


def format_duration_speech(seconds: int) -> str:
    """Format an integer second count into natural spoken English."""
    secs = max(0, int(seconds))
    hours, rem = divmod(secs, 3600)
    minutes, sec = divmod(rem, 60)

    parts: List[str] = []
    if hours:
        parts.append(f"{hours} hour" + ("s" if hours != 1 else ""))
    if minutes:
        parts.append(f"{minutes} minute" + ("s" if minutes != 1 else ""))
    if sec or not parts:
        parts.append(f"{sec} second" + ("s" if sec != 1 else ""))
    return " and ".join(parts)


class TimerManager:
    """Manages active countdown timers and spoken expiry notifications."""

    def __init__(
        self,
        on_timer_expired: Optional[Callable[[TimerEntry], None]] = None,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self._on_expired = on_timer_expired
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._timers: Dict[int, TimerEntry] = {}
        self._next_id = 1

    def set_timer(self, duration_sec: int, label: Optional[str] = None) -> tuple[bool, str, Optional[TimerEntry]]:
        """Schedule a countdown timer for `duration_sec` seconds."""
        if duration_sec <= 0:
            return False, "Please specify a timer duration greater than zero.", None

        now = self._clock()
        clean_label = label.strip() if label else None

        with self._lock:
            tid = self._next_id
            self._next_id += 1
            entry = TimerEntry(
                timer_id=tid,
                duration_sec=int(duration_sec),
                label=clean_label,
                created_at=now,
                expires_at=now + float(duration_sec),
            )
            t = threading.Timer(float(duration_sec), self._handle_fire, args=(tid,))
            t.daemon = True
            entry.timer_obj = t
            self._timers[tid] = entry
            t.start()

        dur_text = format_duration_speech(duration_sec)
        if clean_label:
            msg = f"Timer set for {dur_text} for {clean_label}."
        else:
            msg = f"Timer set for {dur_text}."
        return True, msg, entry

    def _handle_fire(self, timer_id: int) -> None:
        with self._lock:
            entry = self._timers.pop(timer_id, None)
        if entry is not None and self._on_expired is not None:
            self._on_expired(entry)

    def get_status(self) -> tuple[bool, str]:
        """Return remaining time on the next expiring timer."""
        now = self._clock()
        with self._lock:
            active = sorted(self._timers.values(), key=lambda e: e.expires_at)

        if not active:
            return False, "You have no active timers right now."

        parts: List[str] = []
        for entry in active:
            rem = max(0, round(entry.expires_at - now))
            rem_text = format_duration_speech(rem)
            if entry.label:
                parts.append(f"{rem_text} left on {entry.label}")
            else:
                parts.append(f"{rem_text} left")
        return True, "; ".join(parts) + "."

    def cancel_all(self) -> tuple[bool, str]:
        """Cancel all active timers cleanly."""
        with self._lock:
            entries = list(self._timers.values())
            self._timers.clear()

        if not entries:
            return False, "There are no active timers to cancel."

        for entry in entries:
            if entry.timer_obj is not None:
                entry.timer_obj.cancel()

        count = len(entries)
        msg = "Timer cancelled." if count == 1 else f"Cancelled {count} active timers."
        return True, msg

    def stop(self) -> None:
        """Stop all timers during daemon shutdown without raising errors."""
        with self._lock:
            entries = list(self._timers.values())
            self._timers.clear()
        for entry in entries:
            if entry.timer_obj is not None:
                entry.timer_obj.cancel()
