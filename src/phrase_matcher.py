"""Zero-LLM CPU Approximate Phrase Matcher & Semantic Slot Extractor.

Combines character n-gram TF-IDF similarity (`scikit-learn`) with directional
polarity guards and slot extraction so Mini Alexa understands paraphrased,
out-of-order, and lightly misspelled commands in < 3 ms with zero GPU VRAM.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity


@dataclass
class ApproximateMatch:
    """Resolved approximate intent candidate with extracted slot values."""

    route_key: str
    query: Optional[str] = None
    value: Optional[int] = None
    confidence: float = 0.0


# Canonical paraphrase exemplars mapped to discrete route keys.
# Keep exemplars concise and varied so char_wb (2,4) vectors capture natural phrasings.
PHRASE_EXEMPLARS: Tuple[Tuple[str, str], ...] = (
    # Brightness & Display
    ("BRIGHTNESS_DOWN", "lower screen brightness"),
    ("BRIGHTNESS_DOWN", "turn down the display brightness"),
    ("BRIGHTNESS_DOWN", "dim the screen a bit"),
    ("BRIGHTNESS_DOWN", "make the screen dimmer"),
    ("BRIGHTNESS_DOWN", "screen is way too bright"),
    ("BRIGHTNESS_DOWN", "display is hurting my eyes"),
    ("BRIGHTNESS_DOWN", "reduce monitor brightness"),
    ("BRIGHTNESS_UP", "increase screen brightness"),
    ("BRIGHTNESS_UP", "turn up display brightness"),
    ("BRIGHTNESS_UP", "make the screen brighter"),
    ("BRIGHTNESS_UP", "screen is too dark brighten it"),
    ("BRIGHTNESS_UP", "boost monitor brightness"),
    ("BRIGHTNESS_SET", "set screen brightness to percent"),
    ("BRIGHTNESS_SET", "change brightness level to percent"),
    ("NIGHT_LIGHT_TOGGLE", "toggle night light"),
    ("NIGHT_LIGHT_TOGGLE", "turn on blue light filter"),
    ("NIGHT_LIGHT_TOGGLE", "enable eye comfort warm screen mode"),
    ("NIGHT_LIGHT_TOGGLE", "switch night mode on display"),
    # Power, Battery, Time, Lock, Screenshot
    ("BATTERY_STATUS", "how much battery is left"),
    ("BATTERY_STATUS", "check laptop battery percentage"),
    ("BATTERY_STATUS", "is my laptop charging"),
    ("SYSTEM_TIME", "what time is it right now"),
    ("SYSTEM_TIME", "tell me current time and date"),
    ("LOCK_SCREEN", "lock my screen"),
    ("LOCK_SCREEN", "lock the computer laptop"),
    ("SCREENSHOT", "take a screenshot of the screen"),
    ("SCREENSHOT", "capture screen image"),
    # Timers & Reminders
    ("TIMER_SET", "set a timer for minutes seconds"),
    ("TIMER_SET", "start countdown timer"),
    ("TIMER_SET", "remind me in minutes seconds"),
    ("TIMER_SET", "wake me in minutes"),
    ("TIMER_STATUS", "how much time is left on timer"),
    ("TIMER_STATUS", "check my active timers"),
    ("TIMER_CANCEL", "cancel stop clear the timer"),
    ("TIMER_CANCEL", "turn off countdown alarm"),
    # Window Management
    ("WINDOW_MINIMIZE", "minimize this window app"),
    ("WINDOW_MINIMIZE", "hide window down to taskbar"),
    ("WINDOW_MAXIMIZE", "maximize make window full size"),
    ("WINDOW_MAXIMIZE", "expand window fullscreen"),
    ("WINDOW_RESTORE", "restore unminimize bring window back up"),
    ("WINDOW_SNAP_LEFT", "snap window to left half"),
    ("WINDOW_SNAP_LEFT", "move window to the left side"),
    ("WINDOW_SNAP_RIGHT", "snap window to right half"),
    ("WINDOW_SNAP_RIGHT", "put window on right side"),
    ("WINDOW_FOCUS", "switch to window app"),
    ("WINDOW_FOCUS", "bring window to front focus"),
    ("WINDOW_CLOSE", "close kill shut down this window app"),
    # App Launching
    ("OPEN_APP", "open launch start application"),
    ("OPEN_APP", "fire up open browser editor files calculator settings"),
    # Screen Pointer & Click Automation
    ("FIND_ON_SCREEN", "where do i click to close button"),
    ("FIND_ON_SCREEN", "show me where the button tab menu is"),
    ("FIND_ON_SCREEN", "point out button on screen"),
    ("CLICK_ON_SCREEN", "click on button tab menu"),
    ("CLICK_ON_SCREEN", "press tap hit that button on screen"),
    ("SCROLL_DOWN", "scroll down the page"),
    ("SCROLL_DOWN", "move page further down"),
    ("SCROLL_UP", "scroll up top of page"),
    ("SCROLL_UP", "go back up the page"),
    # Audio & Playback
    ("VOLUME_UP", "make audio music louder raise volume"),
    ("VOLUME_DOWN", "make audio music softer quieter lower volume"),
    ("PAUSE", "stop pausing music playback shut up"),
    ("PLAY", "resume continue playing song music"),
    ("NEXT", "skip to the next song track"),
    ("PREVIOUS", "go back play previous song track"),
    ("MUTE", "mute audio silence sound"),
    ("UNMUTE", "unmute bring sound audio back"),
    ("HOW_ARE_YOU", "how is it going how are you feeling today"),
)

_KNOWN_APP_NAMES: Tuple[str, ...] = (
    "google chrome",
    "vs code",
    "visual studio code",
    "file manager",
    "text editor",
    "system settings",
    "firefox",
    "chrome",
    "chromium",
    "notepad",
    "kwrite",
    "kate",
    "terminal",
    "kitty",
    "konsole",
    "spotify",
    "dolphin",
    "files",
    "vscode",
    "code",
    "calculator",
    "settings",
    "discord",
    "obsidian",
    "vlc",
    "gimp",
    "thunderbird",
)

# Domain anchor tokens: approximate matching rejects purely conversational chatter
# lacking any desktop/media/utility/question signal.
_DOMAIN_ANCHOR_RE = re.compile(
    r"\b(?:bright\w*|brit\w*|dim\w*|dark\w*|screen|scren\w*|display\w*|monitor\w*|night\s*light|blue\s*light|eyes?|"
    r"battery|batery|charg\w*|power|time|date|clock|lock|screenshot|capture|"
    r"timer|timr|alarm|countdown|remind\w*|minute\w*|second\w*|hour\w*|"
    r"window|tab|button|click|press|tap|scroll|snap|tile|minimi[sz]\w*|maximi[sz]\w*|"
    r"restore|unminimi[sz]\w*|focus|switch|open|launch|start|close|shut|exit|quit|"
    r"volume|loud\w*|soft\w*|quiet\w*|mute|unmute|sound|audio|music|song|track|spotify|"
    r"firefox|firef\w*|chrome|chrom\w*|notepad|notep\w*|kwrite|kate|terminal|kitty|konsole|dolphin|vscode|calculator|settings|"
    r"feeling|doing|going)\b",
    re.IGNORECASE,
)

_UP_CUES = re.compile(r"\b(?:up|increase|raise|higher|brighter|brighten|louder|boost|more|too\s+dark|upward)\b", re.I)
_DOWN_CUES = re.compile(
    r"\b(?:down|decrease|lower|dim\w*|softer|quieter|reduce|less|too\s+bright|hurt\w*\s+(?:my\s+)?eyes?|downward)\b",
    re.I,
)
_LEFT_CUES = re.compile(r"\bleft\b", re.I)
_RIGHT_CUES = re.compile(r"\bright\b", re.I)
_TIMER_UNIT_RE = re.compile(r"\b(\d+|a|one|two|three|four|five|ten|fifteen|twenty|thirty|half)\s*(?:sec(?:ond)?s?|min(?:ute)?s?|hr|hours?)\b", re.I)

_WORD_NUMS: Dict[str, int] = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40,
    "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100,
}


def parse_duration_seconds(text: str) -> Optional[int]:
    """Parse natural timer durations such as '5 minutes', 'twenty five minutes', 'half an hour'."""
    lower = (text or "").lower()
    if re.search(r"\bhalf\s+(?:an\s+)?hour\b", lower):
        return 1800
    if re.search(r"\bquarter\s+(?:of\s+an\s+)?hour\b", lower):
        return 900

    total = 0
    matched = False
    for m in re.finditer(
        r"\b(\d+|(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)(?:[\s-]+(?:one|two|three|four|five|six|seven|eight|nine))?"
        r"|a|an|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen)\s*"
        r"(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b",
        lower,
    ):
        num_raw, unit = m.group(1), m.group(2).lower()
        if num_raw.isdigit():
            val = int(num_raw)
        else:
            val = sum(_WORD_NUMS.get(tok, 0) for tok in num_raw.replace("-", " ").split())
            if val <= 0:
                val = 1
        if unit.startswith("h"):
            total += val * 3600
        elif unit.startswith("m"):
            total += val * 60
        else:
            total += val
        matched = True

    return total if matched and total > 0 else None


def extract_app_slot(text: str, extra_apps: Sequence[str] = ()) -> Optional[str]:
    """Extract the most likely application name mentioned in `text`."""
    lower = re.sub(r"[?!.,'\"]+", " ", (text or "").lower())
    candidates = list(_KNOWN_APP_NAMES) + sorted(extra_apps, key=len, reverse=True)
    for app in candidates:
        if re.search(rf"\b{re.escape(app.lower())}\b", lower):
            return app.lower()
    return None


class PhraseMatcher:
    """Fast CPU-only approximate phrase matcher grounded in semantic & directional guards."""

    def __init__(
        self,
        exemplars: Sequence[Tuple[str, str]] = PHRASE_EXEMPLARS,
        min_confidence: float = 0.34,
    ) -> None:
        self.exemplars = list(exemplars)
        self.min_confidence = min_confidence
        self._route_keys = [item[0] for item in self.exemplars]
        texts = [item[1] for item in self.exemplars]

        self._vectorizer = TfidfVectorizer(
            analyzer="char_wb",
            ngram_range=(2, 4),
            sublinear_tf=True,
        )
        self._matrix = self._vectorizer.fit_transform(texts)

    def match(
        self,
        text: str,
        extra_apps: Sequence[str] = (),
    ) -> Optional[ApproximateMatch]:
        """Return best validated ApproximateMatch for `text`, or None if out-of-domain."""
        cleaned = re.sub(r"[?!.,'\"]+", " ", (text or "").strip().lower())
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if not cleaned or len(cleaned) < 4:
            return None

        if not _DOMAIN_ANCHOR_RE.search(cleaned):
            return None

        # Strip filler greetings/pleasantries so core command similarity rises sharply
        stripped = re.sub(
            r"^(?:(?:hey|hi|ok|okay)\s+)?(?:alexa|please|can\s+you|could\s+you|would\s+you|"
            r"will\s+you|yo|just|hey)\s+",
            "",
            cleaned,
        ).strip()
        stripped = re.sub(r"\s+(?:please|right\s+now|now|for\s+me|a\s+bit|slightly)$", "", stripped).strip()
        probe = stripped or cleaned

        vec = self._vectorizer.transform([probe])
        sims = cosine_similarity(vec, self._matrix)[0]
        ranked_indices = np.argsort(sims)[::-1]

        for idx in ranked_indices[:8]:
            score = float(sims[idx])
            if score < self.min_confidence:
                break
            route = self._route_keys[int(idx)]
            if self._passes_semantic_guard(route, cleaned):
                q, val = self._extract_slots(route, cleaned, extra_apps=extra_apps)
                return ApproximateMatch(route_key=route, query=q, value=val, confidence=score)

        return None

    @staticmethod
    def _passes_semantic_guard(route: str, text: str) -> bool:
        """Prevent directional or category inversions among near-neighbor phrases."""
        has_up = bool(_UP_CUES.search(text))
        has_down = bool(_DOWN_CUES.search(text))
        has_brightness_word = bool(re.search(r"\b(?:bright\w*|brit\w*|dim\w*|dark\w*|display|screen|scren\w*|monitor|eyes?)\b", text))
        has_volume_word = bool(re.search(r"\b(?:vol\w*|sound|audio|loud\w*|soft\w*|quiet\w*|music)\b", text))

        if route in ("BRIGHTNESS_DOWN", "BRIGHTNESS_UP", "BRIGHTNESS_SET"):
            if not has_brightness_word:
                return False
            if route == "BRIGHTNESS_DOWN" and has_up and not has_down:
                return False
            if route == "BRIGHTNESS_UP" and has_down and not has_up:
                return False
            if route == "BRIGHTNESS_SET" and not re.search(r"\b\d+\b", text):
                return False

        if route == "NIGHT_LIGHT_TOGGLE" and not re.search(r"\b(?:night|blue|warm|filter|eyes?|comfort)\b", text):
            return False

        if route == "BATTERY_STATUS" and not re.search(r"\b(?:battery|charg\w*|power)\b", text):
            return False

        if route == "SYSTEM_TIME" and not re.search(r"\b(?:time|date|day)\b", text):
            return False

        if route == "LOCK_SCREEN":
            if not (
                re.search(r"\block\b", text)
                and re.search(r"\b(?:screen|computer|laptop|pc|desktop|session|display|system|device|workstation)\b", text)
            ):
                return False

        if route == "SCREENSHOT" and not re.search(r"\b(?:screenshot|capture|snap\s+screen)\b", text):
            return False

        if route == "TIMER_SET" and not (_TIMER_UNIT_RE.search(text) or "half an hour" in text):
            return False
        if route in ("TIMER_STATUS", "TIMER_CANCEL") and not re.search(r"\b(?:timer|countdown|alarm|reminder)\b", text):
            return False

        if route == "WINDOW_SNAP_LEFT" and not _LEFT_CUES.search(text):
            return False
        if route == "WINDOW_SNAP_RIGHT" and not _RIGHT_CUES.search(text):
            return False

        if route == "SCROLL_UP" and (not re.search(r"\b(?:scroll|page|up)\b", text) or (has_down and not has_up)):
            return False
        if route == "SCROLL_DOWN" and (not re.search(r"\b(?:scroll|page|down)\b", text) or (has_up and not has_down)):
            return False

        if route == "FIND_ON_SCREEN":
            if not (
                re.search(r"\b(?:where|show|point|find|locate|highlight)\b", text)
                or re.search(r"\b(?:button|tab|icon|menu|toolbar|bookmark)\b", text)
            ):
                return False

        if route == "CLICK_ON_SCREEN" and not re.search(r"\b(?:click|press|tap|hit|select)\b", text):
            return False

        if route == "VOLUME_UP" and (not has_volume_word or (has_down and not has_up)):
            return False
        if route == "VOLUME_DOWN" and (not has_volume_word or (has_up and not has_down)):
            return False

        if route == "OPEN_APP" and not re.search(r"\b(?:open|launch|start|run|fire\s+up)\b", text):
            return False

        if route in ("WINDOW_MINIMIZE", "WINDOW_MAXIMIZE", "WINDOW_RESTORE", "WINDOW_CLOSE", "WINDOW_FOCUS"):
            if not re.search(
                r"\b(?:minimi[sz]\w*|maximi[sz]\w*|unminimi[sz]\w*|restore|expand|hide|close|shut|kill|focus|switch|bring)\b",
                text,
            ):
                return False
            if route == "WINDOW_CLOSE" and re.search(r"\b(?:close\s+(?:enough|to|by))\b", text):
                return False

        return True

    @staticmethod
    def _extract_slots(
        route: str,
        cleaned: str,
        extra_apps: Sequence[str] = (),
    ) -> Tuple[Optional[str], Optional[int]]:
        """Populate (query, value) appropriate for the matched route key."""
        app = extract_app_slot(cleaned, extra_apps=extra_apps)

        if route == "BRIGHTNESS_SET":
            m = re.search(r"\b(\d+)\b", cleaned)
            val = max(5, min(100, int(m.group(1)))) if m else 50
            return None, val

        if route in ("BRIGHTNESS_UP", "BRIGHTNESS_DOWN", "VOLUME_UP", "VOLUME_DOWN"):
            m = re.search(r"\bby\s+(\d{1,3})\b", cleaned)
            return None, int(m.group(1)) if m else 10

        if route == "TIMER_SET":
            secs = parse_duration_seconds(cleaned)
            lbl_m = re.search(r"\b(?:called|named|for\s+my)\s+([a-z0-9\s]+)$", cleaned)
            lbl = lbl_m.group(1).strip() if lbl_m and not re.search(r"\b(?:sec|min|hour|hr)\b", lbl_m.group(1)) else None
            return lbl, secs

        if route in (
            "OPEN_APP",
            "WINDOW_MINIMIZE",
            "WINDOW_MAXIMIZE",
            "WINDOW_RESTORE",
            "WINDOW_SNAP_LEFT",
            "WINDOW_SNAP_RIGHT",
            "WINDOW_FOCUS",
            "WINDOW_CLOSE",
        ):
            return app, None

        if route in ("FIND_ON_SCREEN", "CLICK_ON_SCREEN"):
            return cleaned, None

        return None, None
