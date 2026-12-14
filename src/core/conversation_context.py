"""Sliding Multi-Turn Conversation & Reference Context for Mini Alexa.

Enables natural 3+ sentence conversations about the same app, UI element, or
action without any LLM (e.g., "where to close firefox" -> "minimize it instead"
-> "what about notepad?"). Thread-safe with automatic TTL decay.
"""

from __future__ import annotations

import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Deque, Dict, Optional, Tuple


@dataclass
class TurnRecord:
    """Single resolved user command and its extracted entity/target slots."""

    raw_text: str
    intent_name: str
    timestamp: float
    app: Optional[str] = None
    window_id: Optional[str] = None
    target_action: Optional[str] = None
    target_point: Optional[Tuple[int, int]] = None
    target_label: Optional[str] = None
    query: Optional[str] = None


_DESKTOP_ACTION_VERBS = re.compile(
    r"\b(?:close|minimi[sz]e|maximi[sz]e|unmaximi[sz]e|restore|focus|switch|"
    r"bring|snap|tile|split|arrange|put|move|open|launch|run|execute|start|find|save|hide|kill|show|pin)\b",
    re.IGNORECASE,
)

# Plural/instance anaphoric references ("one of them", "both of them", "them", "the second one")
_PLURAL_THEM_RE = re.compile(
    r"\b(?:both\s+of\s+them|the\s+two\s+of\s+them|them|those\s+(?:windows|apps)?)\b",
    re.IGNORECASE,
)
_ONE_OF_THEM_RE = re.compile(
    r"\b(?:one|either|any)\s+of\s+(?:them|those)\b",
    re.IGNORECASE,
)
_ORDINAL_ONE_RE = re.compile(
    r"\b(?:the\s+)?(first|1st|second|2nd|third|3rd)\s+one\b",
    re.IGNORECASE,
)

# Standalone anaphoric references in desktop/window commands
_APP_PRONOUN_RE = re.compile(
    r"(?<!\S)(?:the\s+same\s+(?:app|window|one)|that\s+(?:app|window|one)|"
    r"this\s+(?:app|window|one)|the\s+(?:app|window)|it|that(?!\s+(?:link|qr|url|error|tab|reminder)\b))(?=[.,?!]*(?:\s|$))",
    re.IGNORECASE,
)

# Commands explicitly referring to previously pointed UI location ("click it", "click there")
_POINT_CLICK_RE = re.compile(
    r"^(?:(?:(?:hey|ok|okay)\s+)?alexa[\s,]+)?(?:(?:ok|okay|now|yes|yeah|please)\s+)*"
    r"(?:click|press|tap|hit)(?:\s+on)?\s+"
    r"(?:it|there|that|that\s+(?:button|one|icon|tab|spot|place)|here|"
    r"(?:the\s+)?(?:one|button|icon|spot)\s+before\s+that)"
    r"(?:\s+(?:please|now))?[?!.]*$",
    re.IGNORECASE,
)

# Follow-up topic shifts carrying prior action ("what about notepad", "same for chrome")
_TOPIC_SHIFT_RE = re.compile(
    r"^(?:(?:now\s+|and\s+)?(?:what\s+about|how\s+about|(?:do\s+the\s+)?same\s+(?:for|on|with|to)|for)\s+|now\s+)(.+)$",
    re.IGNORECASE,
)

_CHROME_REFERENCE_RE = re.compile(
    r"^(?:(?:(?:hey|hi|ok|okay)\s+)?alexa[\s,]+)?(?:please\s+)?"
    r"(?:open|reopen|visit|go\s+to)\s+(?:it|that\s+(?:site|page)|the\s+same\s+(?:site|page|link))\s+"
    r"in\s+(?:google\s+)?chrome(?:\s+please)?[?!.]*$",
    re.IGNORECASE,
)
_BROWSER_CLOSE_REFERENCE_RE = re.compile(
    r"^(?:(where|how)\s+(?:can\s+i|do\s+i|to)\s+)?close\s+it[?!.]*$", re.IGNORECASE,
)

# Non-app status/media/system words that must never be rewritten into window actions
_NON_APP_TOPIC_RE = re.compile(
    r"\b(?:battery|time|date|timer|timers|alarm|brightness|volume|sound|audio|"
    r"music|song|songs|track|tracks|playlist|screen|display|night\s*light|"
    r"lock|screenshot|scroll|up|down|play|pause|stop|next|previous|check|cancel|set|turn|"
    r"it|this|that|there|here)\b",
    re.IGNORECASE,
)

# Restore / bring back patterns referencing an active window
_BRING_BACK_RE = re.compile(
    r"\b(?:bring\s+(?:it|that|the\s+window|the\s+app)\s+back(?:\s+up)?|"
    r"unminimi[sz]e\s+(?:it|that|the\s+window)|"
    r"pull\s+(?:it|that)\s+back\s+up)\b",
    re.IGNORECASE,
)


class ConversationContext:
    """Tracks recent turns and resolves pronouns / follow-up queries deterministically."""

    def __init__(
        self,
        max_turns: int = 8,
        ttl_sec: float = 90.0,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self.max_turns = max_turns
        self.ttl_sec = ttl_sec
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._turns: Deque[TurnRecord] = deque(maxlen=max_turns)

        self._active_app: Optional[str] = None
        self._active_count: int = 1
        self._active_window_id: Optional[str] = None
        self._last_action: Optional[str] = None
        self._last_target_point: Optional[Tuple[int, int]] = None
        self._last_target_label: Optional[str] = None
        self._screen_links: Deque[Tuple[str, str, float]] = deque(maxlen=max_turns)
        self._reminders: Deque[Tuple[int, float]] = deque(maxlen=max_turns)
        self._last_updated: float = 0.0
        self._history_cursor: Optional[int] = None

    def _is_expired_unlocked(self, now: float) -> bool:
        return bool(self._last_updated and (now - self._last_updated) > self.ttl_sec)

    def clear(self) -> None:
        """Reset all stored conversation turns and entity bindings."""
        with self._lock:
            self._turns.clear()
            self._active_app = None
            self._active_count = 1
            self._active_window_id = None
            self._last_action = None
            self._last_target_point = None
            self._last_target_label = None
            self._screen_links.clear()
            self._reminders.clear()
            self._last_updated = 0.0
            self._history_cursor = None

    def remember_screen_link(self, url: Optional[str], qr_payload: Optional[str] = None) -> None:
        """Remember the last observed URL and QR payload for short-lived follow-ups."""
        now = self._clock()
        with self._lock:
            if url:
                self._screen_links.append(("url", url, now))
            if qr_payload:
                self._screen_links.append(("qr", qr_payload, now))

    def recent_screen_link(self, *, qr_only: bool = False, previous: bool = False) -> Optional[str]:
        cutoff = self._clock() - self.ttl_sec
        with self._lock:
            links = dict.fromkeys(link for kind, link, stamp in reversed(self._screen_links)
                                  if stamp >= cutoff and (not qr_only or kind == "qr"))
            return next(iter(list(links)[int(previous):]), None)

    def remember_reminder(self, reminder_id: int) -> None:
        with self._lock:
            self._reminders.append((reminder_id, self._clock()))

    def recent_reminder(self, *, previous: bool = False) -> Optional[int]:
        cutoff = self._clock() - self.ttl_sec
        with self._lock:
            ids = dict.fromkeys(reminder_id for reminder_id, stamp in reversed(self._reminders) if stamp >= cutoff)
            return next(iter(list(ids)[int(previous):]), None)

    def recent_chrome_site(self) -> Optional[str]:
        cutoff = self._clock() - self.ttl_sec
        with self._lock:
            return next((turn.query for turn in reversed(self._turns)
                         if turn.timestamp >= cutoff and turn.intent_name == "OPEN_IN_CHROME" and turn.query), None)

    @staticmethod
    def is_chrome_reference(text: str) -> bool:
        return bool(_CHROME_REFERENCE_RE.fullmatch(text.strip()))

    def record_turn(
        self,
        raw_text: str,
        intent_name: str,
        app: Optional[str] = None,
        app_count: Optional[int] = None,
        window_id: Optional[str] = None,
        target_action: Optional[str] = None,
        target_point: Optional[Tuple[int, int]] = None,
        target_label: Optional[str] = None,
        query: Optional[str] = None,
    ) -> None:
        """Persist a completed command turn and refresh active entity slots."""
        now = self._clock()
        with self._lock:
            if self._is_expired_unlocked(now):
                self._turns.clear()
                self._active_app = None
                self._active_count = 1
                self._active_window_id = None
                self._last_action = None
                self._last_target_point = None
                self._last_target_label = None

            rec = TurnRecord(
                raw_text=raw_text,
                intent_name=intent_name,
                timestamp=now,
                app=app,
                window_id=window_id,
                target_action=target_action,
                target_point=target_point,
                target_label=target_label,
                query=query,
            )
            self._turns.append(rec)
            self._last_updated = now
            self._history_cursor = None

            if app:
                # If topic switched to a different app without specifying a new point, clear old coordinates
                if self._active_app and self._active_app.lower() != app.lower() and target_point is None:
                    self._last_target_point = None
                    self._last_target_label = None
                    self._active_count = 1
                    self._active_window_id = None
                self._active_app = app
                if app_count is not None:
                    self._active_count = max(1, int(app_count))
            if window_id:
                self._active_window_id = window_id
            if target_action:
                self._last_action = target_action
            if target_point is not None:
                self._last_target_point = target_point
            elif target_action in ("minimize", "close", "snap_left", "snap_right"):
                # Moving/hiding window invalidates old on-screen button coordinates
                self._last_target_point = None
                self._last_target_label = None
            if target_label:
                self._last_target_label = target_label

    def recall_turn(self, step_back: bool = False) -> Tuple[Optional[TurnRecord], str]:
        """Recall the latest or earlier spoken command using a stateful backward cursor.

        Returns `(record, status)` where `status` is `'ok'`, `'empty'`, or `'oldest'`.
        """
        now = self._clock()
        with self._lock:
            if self._is_expired_unlocked(now) or not self._turns:
                self._history_cursor = None
                return None, "empty"

            n = len(self._turns)
            if not step_back:
                self._history_cursor = n - 1
                return self._turns[self._history_cursor], "ok"

            if self._history_cursor is None:
                # Stepping back without a prior 'repeat' starts one before the latest turn
                if n < 2:
                    self._history_cursor = 0
                    return None, "oldest"
                self._history_cursor = n - 2
                return self._turns[self._history_cursor], "ok"

            if self._history_cursor <= 0:
                return None, "oldest"

            self._history_cursor -= 1
            return self._turns[self._history_cursor], "ok"

    def get_snapshot(self) -> Dict[str, Any]:
        """Return active context state if within TTL, else empty defaults."""
        now = self._clock()
        with self._lock:
            if self._is_expired_unlocked(now):
                return {
                    "active_app": None,
                    "active_window_id": None,
                    "last_action": None,
                    "last_target_point": None,
                    "last_target_label": None,
                    "turn_count": 0,
                }
            return {
                "active_app": self._active_app,
                "active_count": self._active_count,
                "active_window_id": self._active_window_id,
                "last_action": self._last_action,
                "last_target_point": self._last_target_point,
                "last_target_label": self._last_target_label,
                "turn_count": len(self._turns),
            }

    @staticmethod
    def is_anaphoric_click(text: str) -> bool:
        """Return True when `text` is a pronoun/deictic click ('click it', 'click there')."""
        return bool(_POINT_CLICK_RE.match((text or "").strip()))

    def clear_screen_target(self) -> None:
        """Invalidate a highlighted coordinate before entering a different UI scope."""
        with self._lock:
            self._last_target_point = None
            self._last_target_label = None

    def resolve_click_target(self, text: str) -> Optional[Dict[str, Any]]:
        """Return prior pointer coordinates when user says 'click it' / 'click there'."""
        if not self.is_anaphoric_click(text):
            return None
        now = self._clock()
        with self._lock:
            if self._is_expired_unlocked(now) or self._last_target_point is None:
                return None
            targets = {}
            for turn in reversed(self._turns):
                if turn.target_point and turn.timestamp >= now - self.ttl_sec:
                    key = (turn.window_id, turn.target_point, turn.target_label)
                    targets.setdefault(key, turn)
            match = next((turn for turn in targets.values()
                          if turn.target_point == self._last_target_point and turn.target_label == self._last_target_label), None)
            if match and "before that" in text.casefold():
                turns = list(targets.values())
                match = next(iter(turns[turns.index(match) + 1:]), None)
            if match is None:
                return None
            if "that tab" in text.casefold() and match.target_action not in ("tab", "close_tab"):
                return None
            return {
                "point": match.target_point,
                "label": match.target_label or match.app or "target",
                "app": match.app,
                "window_id": match.window_id,
                "action": match.target_action or "click",
                "query": match.raw_text,
            }

    def resolve_text(self, text: str, fallback_active_app: Optional[str] = None) -> str:
        """Expand contextual pronouns and follow-up phrasing using recent turns."""
        raw = (text or "").strip()
        if not raw:
            return raw

        if _CHROME_REFERENCE_RE.fullmatch(raw):
            site = self.recent_chrome_site()
            return f"open {site} in chrome" if site else raw

        if re.search(r"\bbefore that[?.!]*$", raw, re.IGNORECASE):
            return raw

        snap = self.get_snapshot()
        active_app = snap["active_app"] or fallback_active_app
        last_action = snap["last_action"]
        last_intent = self._get_last_intent()
        close_reference = _BROWSER_CLOSE_REFERENCE_RE.fullmatch(raw)
        if close_reference and active_app == "chrome" and last_action in {"chrome_tab", "open_site"}:
            return "where to close the current Chrome tab" if close_reference.group(1) else "close the current Chrome tab"

        # 1. Handle topic-shift follow-ups ("what about notepad?", "same for chrome")
        shift_m = _TOPIC_SHIFT_RE.match(raw)
        if shift_m and active_app:
            candidate = shift_m.group(1).strip(" ?!.,")
            # Strip trailing polite words before checking concise app/topic name
            candidate_clean = re.sub(r"\s+(?:please|now|instead)$", "", candidate, flags=re.IGNORECASE).strip()
            is_valid_app_target = (
                candidate_clean
                and len(candidate_clean.split()) <= 3
                and not _DESKTOP_ACTION_VERBS.search(candidate_clean)
                and not _NON_APP_TOPIC_RE.search(candidate_clean)
            )
            if is_valid_app_target:
                if last_intent == "OPEN_IN_CHROME":
                    return f"open {candidate_clean} in chrome"
                if last_action == "chrome_tab":
                    return f"switch to the {candidate_clean} tab in chrome"
                if last_intent == "FIND_ON_SCREEN" and last_action:
                    return f"where to {last_action} {candidate_clean}"
                if last_action:
                    return f"{last_action} {candidate_clean}"

        # 2. Do not touch playback/volume pronouns ("turn it up", "pause it") unless desktop verb present
        if not active_app:
            return raw

        if _BRING_BACK_RE.search(raw):
            rewritten = _BRING_BACK_RE.sub(f"restore {active_app}", raw)
            return self._clean_filler_adverbs(rewritten)

        # Normalize "show/bring that back up" or "minimize it instead"
        has_desktop_verb = bool(_DESKTOP_ACTION_VERBS.search(raw))
        has_question_ref = bool(re.search(r"\b(?:where|how)\b.*\b(?:it|that|that\s+window|that\s+app)\b", raw, re.IGNORECASE))
        active_count = snap.get("active_count", 1)

        if has_desktop_verb and active_count >= 2:
            plural_app = active_app if active_app.endswith("s") else f"{active_app}s"
            if _ONE_OF_THEM_RE.search(raw):
                rewritten = _ONE_OF_THEM_RE.sub(f"one of the {plural_app}", raw)
                return self._clean_filler_adverbs(rewritten)
            if _ORDINAL_ONE_RE.search(raw):
                rewritten = _ORDINAL_ONE_RE.sub(lambda m: f"{m.group(1)} {active_app}", raw)
                return self._clean_filler_adverbs(rewritten)
            if _PLURAL_THEM_RE.search(raw):
                rewritten = _PLURAL_THEM_RE.sub(f"the {active_count} {plural_app}", raw)
                return self._clean_filler_adverbs(rewritten)

        if (has_desktop_verb or has_question_ref) and _APP_PRONOUN_RE.search(raw):
            rewritten = _APP_PRONOUN_RE.sub(active_app, raw)
            return self._clean_filler_adverbs(rewritten)

        return raw

    def _get_last_intent(self) -> Optional[str]:
        now = self._clock()
        with self._lock:
            if self._is_expired_unlocked(now) or not self._turns:
                return None
            return self._turns[-1].intent_name

    @staticmethod
    def _clean_filler_adverbs(text: str) -> str:
        cleaned = re.sub(r"^(?:actually|well|ok|okay|so|and)\s+", "", text.strip(), flags=re.IGNORECASE)
        cleaned = re.sub(r"\s+\binstead\b\s*$", "", cleaned, flags=re.IGNORECASE)
        return re.sub(r"\s+", " ", cleaned).strip()
