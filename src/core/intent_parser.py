"""Deterministic Rule-Based Intent Parser for Mini Alexa Lockscreen.

Parses recognized voice strings into discrete, strongly-typed intents
without relying on any LLM or external cloud service.
"""

from __future__ import annotations

import random
import re
import unicodedata
from dataclasses import dataclass
from enum import Enum, auto
from typing import Dict, List, Optional, Sequence, Tuple

from src.core.browser_commands import BrowserTabCommand, parse_browser_tab_command
from src.core.note_formatter import note_command
from src.core.phrase_matcher import PhraseMatcher, parse_duration_seconds
from src.core.web_targets import known_chrome_host


class IntentType(Enum):
    """Categorized discrete playback and audio control intents."""

    PLAY = auto()
    PAUSE = auto()
    PLAY_PAUSE = auto()
    NEXT = auto()
    PREVIOUS = auto()
    VOLUME_UP = auto()
    VOLUME_DOWN = auto()
    SET_VOLUME = auto()
    MUTE = auto()
    UNMUTE = auto()
    TOGGLE_MUTE = auto()
    SEARCH_AND_PLAY = auto()
    PLAY_PLAYLIST = auto()
    PLAY_RANDOM_MUSIC = auto()
    NEXT_VIDEO = auto()
    PREVIOUS_VIDEO = auto()
    NEXT_PLAYLIST = auto()
    PREVIOUS_PLAYLIST = auto()
    WHAT_IS_PLAYING = auto()
    RECOGNIZE_SONG = auto()
    PLAY_ARTIST = auto()
    PLAY_SOMETHING_ELSE = auto()
    TELL_SHUT_UP = auto()
    HOW_ARE_YOU = auto()
    OPEN_NOTEPAD = auto()
    OPEN_APP = auto()
    TYPE_TEXT = auto()
    START_DICTATION = auto()
    STOP_DICTATION = auto()
    START_NOTES = auto()
    STOP_NOTES = auto()
    FIND_ON_SCREEN = auto()
    READ_SCREEN = auto()
    CHECK_LINK_SAFETY = auto()
    OPEN_CONTEXT_LINK = auto()
    CLICK_ON_SCREEN = auto()
    SCROLL = auto()
    WINDOW_ACTION = auto()
    BRIGHTNESS_UP = auto()
    BRIGHTNESS_DOWN = auto()
    BRIGHTNESS_SET = auto()
    NIGHT_LIGHT_TOGGLE = auto()
    BATTERY_STATUS = auto()
    SYSTEM_STATUS = auto()
    SYSTEM_VOLUME = auto()
    MICROPHONE = auto()
    RADIO_STATUS = auto()
    RADIO_CONTROL = auto()
    WIFI_CONNECT = auto()
    BLUETOOTH_CONNECT = auto()
    SYSTEM_TIME = auto()
    LOCK_SCREEN = auto()
    SCREENSHOT = auto()
    TIMER_SET = auto()
    TIMER_STATUS = auto()
    TIMER_CANCEL = auto()
    REMINDER_SET = auto()
    REMINDER_LIST = auto()
    REMINDER_CANCEL = auto()
    SAVE_ROUTINE = auto()
    DELETE_ROUTINE = auto()
    LIST_ROUTINES = auto()
    WEB_SEARCH = auto()
    CLIPBOARD_READ = auto()
    CLIPBOARD_SEARCH = auto()
    PASTE_COPIED = auto()
    MEET_CONTROL = auto()
    OPEN_IN_CHROME = auto()
    BROWSER_TAB = auto()
    POWER_PROFILE = auto()
    UNSUPPORTED_HARDWARE = auto()
    SPLIT_WINDOWS = auto()
    RUN_IN_TERMINAL = auto()
    STOP_LISTENING = auto()
    START_LISTENING = auto()
    SPEAKER_LOCK_ON = auto()
    SPEAKER_LOCK_OFF = auto()
    RECALL_HISTORY = auto()
    HELP = auto()
    UNKNOWN = auto()
    SEND_CLIPBOARD = auto()
    RING_DEVICE = auto()
    LINK_STATUS = auto()


_DEVICE_NAMES = {
    "laptop": "laptop", "pc": "laptop", "computer": "laptop",
    "phone": "phone", "android": "phone", "mobile": "phone",
}
_DEVICE_CLAUSE = r"(?:my\s+)?(?P<device>{names})"
_PROTECTED_LINK_TEXT = re.compile(r'''"[^"\n]*"|“[^”\n]*”|(?<!\w)'[^'\n]*'(?!\w)|https?://\S+''', re.I)
_EXPLICIT_LINK_CHAIN = re.compile(r"\s*;\s*|(?:\s*,\s*|\s+)(?:and\s+then|then)\s+", re.I)
_FREE_TEXT_COMMAND = re.compile(
    r"^(?:remind\s+me\b|(?:set|add|create|schedule)\s+(?:a\s+)?reminder\b|"
    r"(?:type|write|dictate|teach|remember|save|define|create)\b)", re.I,
)


def extract_device_target(
    raw_transcript: str, aliases: Sequence[str] = (),
) -> tuple[str | None, str]:
    """Extract an explicit route while preserving original case and command arguments."""
    names = {**_DEVICE_NAMES, **{name.casefold(): name.casefold() for name in aliases}}
    pattern = _DEVICE_CLAUSE.format(names="|".join(re.escape(name) for name in sorted(names, key=len, reverse=True)))
    text = raw_transcript.strip()
    masked = _PROTECTED_LINK_TEXT.sub(lambda match: "\0" * len(match[0]), text)
    leading = re.match(rf"^on\s+{pattern}(?:\s*[, :]\s*|\s+)(?=\S)", masked, re.I)
    if leading:
        return names[leading["device"].casefold()], text[leading.end():].strip()
    direct = re.fullmatch(rf"(?:ring|find)\s+{pattern}[.?!]?", masked, re.I)
    direct = direct or re.fullmatch(rf"is\s+{pattern}\s+(?:connected|linked|online)[.?!]?", masked, re.I)
    if direct:
        return names[direct["device"].casefold()], text
    if battery := re.fullmatch(rf"(?:check\s+|what(?:'s| is)\s+)?{pattern}(?:'s)?\s+battery(?:\s+status)?[.?!]?", masked, re.I):
        return names[battery["device"].casefold()], "check battery"
    if lock := re.fullmatch(rf"lock\s+{pattern}[.?!]?", masked, re.I):
        return names[lock["device"].casefold()], "lock screen"
    clipboard = re.fullmatch(
        rf"send\s+(?:what i copied|this link|(?:my|the) clipboard|(?:my|these) live notes|this tab)\s+to\s+{pattern}[.?!]?",
        masked, re.I,
    )
    if clipboard:
        return names[clipboard["device"].casefold()], text
    trailing = re.search(rf"\s+on\s+{pattern}[.?!]?$", masked, re.I)
    if trailing and not _FREE_TEXT_COMMAND.match(masked):
        return names[trailing["device"].casefold()], text[:trailing.start()].rstrip(" ,")
    return None, raw_transcript


def split_link_steps(text: str) -> list[str]:
    masked = _PROTECTED_LINK_TEXT.sub(lambda match: "\0" * len(match[0]), text)
    if _FREE_TEXT_COMMAND.match(masked):
        return [text]
    chunks = []
    start = 0
    for delimiter in _EXPLICIT_LINK_CHAIN.finditer(masked):
        chunks.append(text[start:delimiter.start()].strip())
        start = delimiter.end()
    chunks.append(text[start:].strip())
    return chunks


@dataclass
class ParsedIntent:
    """Structured representation of a parsed voice instruction."""

    intent: IntentType
    raw_text: str
    query: Optional[str] = None
    value: Optional[int] = None
    browser_tab: Optional[BrowserTabCommand] = None
    screen_mode: Optional[str] = None


WORD_TO_NUMBER: Dict[str, int] = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
    "hundred": 100,
    "max": 100,
    "maximum": 100,
    "half": 50,
}


PHONETIC_SONG_CORRECTIONS: Dict[str, str] = {
    "carrier": "Khairiyat",
    "carrier song": "Khairiyat",
    "carrier ya": "Khairiyat",
    "carrier yaa": "Khairiyat",
    "kariyat": "Khairiyat",
    "khariyat": "Khairiyat",
    "khairiyat song": "Khairiyat",
    "channa mere ya": "Channa Mereya",
    "channa mereya": "Channa Mereya",
    "kesariya song": "Kesariya",
    "deliver": "Believer",
    "deliver song": "Believer",
    "the deliver": "Believer",
    "बिलीवर": "Believer",
    "बिलीवर गाना": "Believer",
    "बिल्ली वर": "Believer",
    "दिलिवर": "Believer",
    "दिलिवर गाना": "Believer",
    "स्टारबॉय": "Starboy",
    "स्टार बॉय": "Starboy",
    "शेप ऑफ यू": "Shape of You",
    "शेप ऑफ़ यू": "Shape of You",
    "फेडेड": "Faded",
    "परफेक्ट": "Perfect",
}


CONVERSATIONAL_WORDS = {
    "you", "i", "we", "he", "she", "they", "it", "me", "us", "him", "her", "them",
    "my", "your", "his", "their", "our", "its",
    "what", "where", "when", "why", "who", "which", "how",
    "might", "would", "could", "should", "must", "shall", "will",
    "want", "wants", "wanted", "think", "thinks", "thought", "said", "say", "saying",
    "tell", "tells", "told", "hear", "hears", "heard", "see", "sees", "seen",
    "know", "knows", "knew", "feel", "feels", "felt", "remember", "help",
    "differently", "please", "can", "is", "am", "are", "was", "were",
    "be", "been", "being", "have", "has", "had", "do", "does", "did",
    "phrase", "talking", "speaking", "hello", "bye", "goodbye", "thanks",
    "thank", "okay", "ok", "yes", "yeah", "no", "nope", "never", "mind",
    "cancel", "nothing", "sorry", "excuse", "there", "here", "just", "really",
}


SASSY_HOW_ARE_YOU_EN = [
    "Alive and kickin'! Ready for some beats.",
    "Operating at 100% sass. What are we listening to?",
    "Living the dream inside your lockscreen! What's the vibe?",
    "Better than ever! Drop the beat whenever you're ready.",
]

SASSY_HOW_ARE_YOU_HI = [
    "एकदम मस्त! बताइए क्या बजाऊं?",
    "सब बढ़िया है! कोई तगड़ा गाना चलाऊं?",
    "फुल एनर्जी में! आज क्या सुनने का मूड है?",
]


def get_sassy_how_are_you_response(lang: Optional[str] = None) -> str:
    """Return a randomized witty/sassy response based on requested language."""
    if lang == "hindi":
        return random.choice(SASSY_HOW_ARE_YOU_HI)
    return random.choice(SASSY_HOW_ARE_YOU_EN)


def get_capabilities_summary() -> str:
    """Return a concise spoken-friendly summary of Mini Alexa's capabilities."""
    return (
        "I can play Spotify music, control system volume, mic, brightness, Wi-Fi, and Bluetooth, "
        "open and tile apps or Chrome tabs, run terminal commands, read or search your clipboard, "
        "take live discussion notes, set timers and custom routines, check system status, search the web, "
        "and point or click on screen."
    )


def parse_spoken_number(text: str) -> Optional[int]:
    """Extract a percentage or numeric value (0-100) from digits or words."""
    # Check for direct digits first (e.g., "50", "50%", "9999" clamped to 100)
    digit_match = re.search(r"\b(\d+)\b", text)
    if digit_match:
        digits = digit_match.group(1).lstrip("0")
        return min(100, int(digits or "0")) if len(digits) <= 3 else 100

    # Check for spoken words (e.g. "twenty five", "eighty", "hundred")
    words = re.findall(r"[a-z]+", text.lower())
    total = 0
    found_any = False
    for word in words:
        if word in WORD_TO_NUMBER:
            val = WORD_TO_NUMBER[word]
            if val == 100:
                total = 100
                found_any = True
                break
            total += val
            found_any = True

    if found_any:
        return max(0, min(100, total))
    return None


_ROUTE_TO_INTENT: Dict[str, IntentType] = {
    "PLAY": IntentType.PLAY,
    "PAUSE": IntentType.PAUSE,
    "NEXT": IntentType.NEXT,
    "PREVIOUS": IntentType.PREVIOUS,
    "VOLUME_UP": IntentType.VOLUME_UP,
    "VOLUME_DOWN": IntentType.VOLUME_DOWN,
    "MUTE": IntentType.MUTE,
    "UNMUTE": IntentType.UNMUTE,
    "HOW_ARE_YOU": IntentType.HOW_ARE_YOU,
    "OPEN_APP": IntentType.OPEN_APP,
    "FIND_ON_SCREEN": IntentType.FIND_ON_SCREEN,
    "READ_SCREEN": IntentType.READ_SCREEN,
    "CHECK_LINK_SAFETY": IntentType.CHECK_LINK_SAFETY,
    "CLICK_ON_SCREEN": IntentType.CLICK_ON_SCREEN,
    "SCROLL_UP": IntentType.SCROLL,
    "SCROLL_DOWN": IntentType.SCROLL,
    "BRIGHTNESS_UP": IntentType.BRIGHTNESS_UP,
    "BRIGHTNESS_DOWN": IntentType.BRIGHTNESS_DOWN,
    "BRIGHTNESS_SET": IntentType.BRIGHTNESS_SET,
    "NIGHT_LIGHT_TOGGLE": IntentType.NIGHT_LIGHT_TOGGLE,
    "BATTERY_STATUS": IntentType.BATTERY_STATUS,
    "SYSTEM_TIME": IntentType.SYSTEM_TIME,
    "LOCK_SCREEN": IntentType.LOCK_SCREEN,
    "SCREENSHOT": IntentType.SCREENSHOT,
    "TIMER_SET": IntentType.TIMER_SET,
    "TIMER_STATUS": IntentType.TIMER_STATUS,
    "TIMER_CANCEL": IntentType.TIMER_CANCEL,
}

_WINDOW_ROUTE_ACTIONS: Dict[str, str] = {
    "WINDOW_MINIMIZE": "minimize",
    "WINDOW_MAXIMIZE": "maximize",
    "WINDOW_RESTORE": "restore",
    "WINDOW_SNAP_LEFT": "snap_left",
    "WINDOW_SNAP_RIGHT": "snap_right",
    "WINDOW_FOCUS": "focus",
    "WINDOW_CLOSE": "close",
}

_CONFIRM_YES_RE = re.compile(
    r"^(?:(?:(?:hey|ok|okay)\s+)?alexa\s+)?"
    r"(?:(?:ok|okay|yes|yeah)\s+)?"
    r"(?:yes|yeah|yep|yup|sure|confirm|confirmed|go\s+ahead|do\s+it|proceed|ok|okay|affirmative|हाँ|हां|जी)"
    r"(?:\s+please)?$",
    re.IGNORECASE,
)
_CONFIRM_NO_RE = re.compile(
    r"^(?:(?:hey|ok|okay)\s+alexa\s+)?(?:no|nope|nah|cancel|abort|never\s+mind|stop|don\s*t|do\s+not|reject|नहीं|रद्द)\b",
    re.IGNORECASE,
)
_CONFIRM_HARD_NO_RE = re.compile(
    r"\b(?:cancel|abort|never\s+mind|reject|don\s*t|do\s+not|stop|nope|nah|नहीं|रद्द)\b",
    re.IGNORECASE,
)
_CONFIRM_SELF_CORRECT_YES_RE = re.compile(
    r"^no\s+(?:wait|actually)\s+(?:go\s+ahead|do\s+it|proceed|confirm)(?:\s+please)?$",
    re.IGNORECASE,
)

_SCREEN_MODES = {
    "pointer": r"(?:what(?:s| is) under (?:(?:my|the) )?(?:mouse(?: pointer)?|cursor|pointer)|where is (?:my|the) (?:mouse(?: pointer)?|cursor|pointer)|what am i pointing at)",
    "motion": r"(?:am i moving (?:my|the) mouse|is (?:my|the) (?:mouse|cursor|pointer) moving)",
    "history": r"(?:what did i have open before (?:this|that)|what was i just looking at|what was (?:open|on my screen) before (?:this|that))",
    "summary": r"(?:summarize (?:(?:whats|what is) on )?(?:my|the|this) screen|give me (?:a )?(?:quick )?summary of (?:my|the|this) screen)",
    "full": r"read(?: out)? (?:everything|all(?: the)? text)(?: (?:on|from))? (?:my|the|this) screen",
    "recognize": r"(?:scan (?:the )?(?:qr|barcode)(?: code)?(?: on (?:my|the) screen)?|open google lens)",
    "generic": (
        r"(?:describe|read(?: (?:whats|what is) on)?|scan|check|see|whats(?: on)?|what is(?: on)?)"
        r" (?:my|the|this) screen"
    ),
    "targeted": (
        r"(?:(?:whats|what is|what does) (?:that|this) error(?: say)?|read (?:that|this) error"
        r"|(?:look up|search(?: for)?) (?:(?:whats|what is) on )?(?:my|the) screen"
        r"|(?:read|find|show(?: me)?|check) (?:the |any )?.+ on (?:my|the|this) screen)"
    ),
}

_CONTEXT_LINK_RE = re.compile(
    r"open (?:(?:this|that) link|(?:the |that )qr(?: (?:code|link))?"
    r"|(?:the |a )link on (?:my|the|this) screen|(?:the )?previous link|the link before that)(?: in chrome)?"
    r"|(?:open|reopen|visit|go to) (?:it|that (?:site|page)|the same (?:site|page|link)) in (?:google )?chrome"
)

_REDIRECT_CHECK_RE = re.compile(r"(?:check|inspect|peek at|show(?: me)?) (?:the )?redirects? (?:for|of) .+")
_MEET_MIC = r"(?:mic(?:rophone)?)"
_MEET_CAM = r"(?:cam(?:era)?|video)"
_MEET_DEVICES = rf"(?:{_MEET_MIC} and (?:the )?{_MEET_CAM}|{_MEET_CAM} and (?:the )?{_MEET_MIC})"
_MEET_MEDIA_RE = re.compile(rf"(?:turn off|switch off|mute|disable) (?:the )?({_MEET_DEVICES}|{_MEET_MIC}|{_MEET_CAM})")
_TEMPORAL_ACTIONS = {
    "opening": "open", "turning": "turn", "switching": "switch", "muting": "mute",
    "disabling": "disable", "pasting": "paste", "joining": "join", "clicking": "click",
    "reading": "read", "closing": "close", "minimizing": "minimize",
}


def parse_confirmation_reply(raw_transcript: str) -> Optional[bool]:
    """Return True for confirmation, False for cancellation, None if unclear."""
    cleaned = re.sub(r"[?!.,'\"]+", " ", (raw_transcript or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return None
    if _CONFIRM_HARD_NO_RE.search(cleaned):
        return False
    if _CONFIRM_SELF_CORRECT_YES_RE.fullmatch(cleaned):
        return True
    if _CONFIRM_NO_RE.match(cleaned):
        return False
    if _CONFIRM_YES_RE.fullmatch(cleaned):
        return True
    return None


_OPEN_IN_CHROME_RE = re.compile(
    r"^(?:(?:(?:hey|hi|ok|okay)\s+)?alexa[\s,]+|(?:please|can you|could you|would you)\s+)*"
    r"(?:open|visit|go\s+to)\s+(.+?)\s+in\s+"
    r"(?:(?:a\s+)?new\s+tab\s+in\s+(?:google\s+)?chrome|(?:a\s+)?new\s+(?:google\s+)?chrome\s+tab|(?:google\s+)?chrome)"
    r"(?:\s+(?:please|now|right now))?[?!.]*$",
    re.IGNORECASE,
)

_NETWORK_CONNECT_RE = re.compile(
    r"^(?:(?:(?:hey|hi|ok|okay)\s+)?alexa[\s,]+|(?:please|can you|could you|would you)\s+)*"
    r"(?:connect|join)\s+(?:to\s+)?"
    r"(?:(wi[\s-]?fi|bluetooth)(?:\s+(?:network|device|profile))?(?:\s+(?:to|named|called))?\s+(.+)"
    r"|(.+?)\s+(?:over|via|using)\s+(wi[\s-]?fi|bluetooth)[?!.]*)$",
    re.IGNORECASE,
)


class IntentParser:
    """Parses spoken natural language commands into structured audio/desktop actions."""

    def __init__(self, extra_app_names: Sequence[str] = (), wake_word: str = "alexa") -> None:
        self.extra_app_names = tuple(extra_app_names)
        self.wake_word = (wake_word or "alexa").strip().lower() or "alexa"
        self._custom_wake_prefix_re = (
            re.compile(rf"^(?:(?:hey|hi|ok|okay)\s+)?{re.escape(self.wake_word)}(?:\s+|$)", re.IGNORECASE)
            if self.wake_word != "alexa"
            else None
        )
        self._phrase_matcher = PhraseMatcher()

    # Leading prefixes to strip (wake words, pleasantries, conversational filler, acoustic artifacts)
    STRIP_PREFIXES_REGEX = re.compile(
        r"^(?:(?:hey\s+|hi\s+|ok\s+)?alexa|please|can\s+you|could\s+you|would\s+you|spotify|just|the|a|an|to|and|uh|um|so"
        r"|(?:हे\s+|अरे\s+|ओके\s+)?(?:आलेक्सा|एलेक्सा|अलेक्सा)|कृपया|जरा|अपने|अपना|अपनी)\s+",
        re.IGNORECASE,
    )

    # Trailing pleasantries
    STRIP_SUFFIXES_REGEX = re.compile(
        r"\s+(?:please|spotify|right\s+now|now|for\s+me)$",
        re.IGNORECASE,
    )

    def normalize(self, text: str) -> str:
        """Clean and normalize transcript text for deterministic matching."""
        cleaned = text.strip().lower().replace("’", "'")
        # Handle contractions before stripping punctuation
        cleaned = re.sub(r"\bwhat's\b", "what is", cleaned)
        cleaned = re.sub(r"\bit's\b", "it is", cleaned)
        cleaned = re.sub(r"\'s\b", "", cleaned)
        # Strip punctuation while preserving Unicode letters, numbers, and combining vowel marks (matras)
        cleaned = "".join(
            c if (c == "%" or not (unicodedata.category(c).startswith("P") or unicodedata.category(c).startswith("S"))) else " "
            for c in cleaned
        )
        cleaned = re.sub(r"\s+", " ", cleaned).strip()

        # Repeatedly strip leading prefixes
        while True:
            stripped = self.STRIP_PREFIXES_REGEX.sub("", cleaned).strip()
            if self._custom_wake_prefix_re is not None:
                stripped = self._custom_wake_prefix_re.sub("", stripped).strip()
            if stripped == cleaned:
                break
            cleaned = stripped

        # Strip acoustic chime artifact / filler words before play or media verbs (e.g. "up, play ...", "app, play ...")
        cleaned = re.sub(
            r"^(?:up|app|ah|oh)\s+(play|put\s+on|listen\s+to|start|pause|resume|stop|next|prev|previous)\b",
            r"\1",
            cleaned,
        )

        # Strip trailing pleasantries
        cleaned = self.STRIP_SUFFIXES_REGEX.sub("", cleaned).strip()
        return cleaned

    def split_chained_commands(self, raw_transcript: str) -> List[str]:
        """Split compound commands on conjunctions/commas while protecting songs and dictation."""
        text = (raw_transcript or "").strip()
        if not text:
            return []
        if note_command(text):
            return [text]

        norm_full = self.normalize(text)
        if re.match(r"^(?:remind me|(?:set|add|create)(?: a)? reminder)\b", norm_full):
            return [text]
        if re.match(r"^(?:remember(?:\s+that)?|save\s+routine|define\s+routine)\s+.+?\s+(?:means|to\s+run|as)\s+.+$", norm_full):
            return [text]

        chrome = _OPEN_IN_CHROME_RE.fullmatch(text)
        if chrome and not re.search(r"\s", chrome.group(1)):
            return [text]
        network = _NETWORK_CONNECT_RE.fullmatch(text)
        if network and (network.group(2) or network.group(3)).startswith(('"', "'")):
            return [text]

        # Protect confirmation replies like "no, wait, go ahead" from comma splitting
        if parse_confirmation_reply(text) is not None:
            return [text]

        # Strip leading wake word ("Alexa, ..." or custom wake word) so a comma isn't treated as a clause
        wake_alt = f"{re.escape(self.wake_word)}|" if self.wake_word != "alexa" else ""
        work = re.sub(
            rf"^(?:(?:hey|hi|ok|okay)\s+)?(?:{wake_alt}alexa|आलेक्सा|एलेक्सा|अलेक्सा)[\s,]+",
            "",
            text,
            flags=re.IGNORECASE,
        ).strip()
        if not work:
            return [text]

        parts = re.split(
            rf"\s*,\s*(?:(?:and\s+then|then|and)\s+)?|\s+(?:and\s+then|then)\s+"
            rf"|\s+and\s+(?!(?:the\s+)?(?:{_MEET_MIC}|{_MEET_CAM})\b)",
            work,
            flags=re.IGNORECASE,
        )
        parts = [p.strip() for p in parts if p and p.strip()]
        merged: List[str] = []
        idx = 0
        while idx < len(parts):
            seg = parts[idx]
            norm_seg = self.normalize(seg)
            if re.match(r"^(?:type|write|remind me)\b", norm_seg):
                merged.append(" and ".join(parts[idx:]))
                break
            earlier = re.fullmatch(r"(.+?)\s+after\s+(?:i\s+|you\s+)?(.+)", seg, re.IGNORECASE)
            if earlier:
                later, action = earlier.groups()
                first, _, rest = action.partition(" ")
                action = f"{_TEMPORAL_ACTIONS.get(first.casefold(), first)} {rest}".strip()
                if all(
                    self.parse(clause, allow_song_fallback=False).intent not in (IntentType.UNKNOWN, IntentType.WEB_SEARCH)
                    for clause in (later, action)
                ):
                    merged.extend((action, later))
                else:
                    merged.append(seg)
            else:
                merged.append(seg)
            idx += 1

        if len(merged) <= 1:
            return [text]

        parsed_chunks = [self.parse(chunk, allow_song_fallback=False) for chunk in merged]
        if all(p.intent != IntentType.UNKNOWN for p in parsed_chunks):
            return merged
        return [text]

    def parse(self, raw_transcript: str, allow_song_fallback: bool = True) -> ParsedIntent:
        """Parse raw speech transcript into a ParsedIntent."""
        notes = note_command(raw_transcript)
        if notes:
            return ParsedIntent(IntentType.START_NOTES if notes == "start" else IntentType.STOP_NOTES, raw_transcript)
        normalized = self.normalize(raw_transcript)
        if not normalized:
            return ParsedIntent(intent=IntentType.UNKNOWN, raw_text=raw_transcript)

        target, command = extract_device_target(raw_transcript)
        explicit_link = target and command == raw_transcript.strip()
        if explicit_link and re.match(r"^(?:ring|find)\b", normalized):
            return ParsedIntent(IntentType.RING_DEVICE, raw_transcript, query=target)
        if explicit_link and re.match(r"^is\b", normalized):
            return ParsedIntent(IntentType.LINK_STATUS, raw_transcript, query=target)
        if explicit_link and re.match(r"^send\b", normalized):
            return ParsedIntent(IntentType.SEND_CLIPBOARD, raw_transcript, query=target)

        if re.fullmatch(r"(?:(?:don ?t|do not) listen to others|only listen to me|ignore other voices)", normalized):
            return ParsedIntent(IntentType.SPEAKER_LOCK_ON, raw_transcript)
        if re.fullmatch(r"(?:you can listen to others|listen to everyone again)", normalized):
            return ParsedIntent(IntentType.SPEAKER_LOCK_OFF, raw_transcript)
        if re.fullmatch(r"(?:learn|enroll|train|register) (?:me|(?:my|the owner) (?:voice|voiceprint))", normalized):
            return ParsedIntent(IntentType.UNKNOWN, raw_transcript)

        if re.match(r"^(?:remind me|(?:set|said|add|create)(?: a)? (?:reminder|alarm))\b", normalized):
            original = re.search(
                r"(?:\bremind\s+me\b|\b(?:set|said|add|create)(?:\s+a)?\s+(?:reminder|alarm)\b(?:\s+for\s+me)?)\s*(.*)",
                raw_transcript,
                re.IGNORECASE | re.DOTALL,
            )
            return ParsedIntent(IntentType.REMINDER_SET, raw_transcript, query=original[1].strip() if original else "")
        if re.fullmatch(r"(?:what are my|list(?: my)?|show(?: me)?(?: my)?) reminders", normalized):
            return ParsedIntent(IntentType.REMINDER_LIST, raw_transcript)
        if re.fullmatch(r"(?:cancel|delete|remove) (?:it|that reminder|this reminder|(?:the )?previous reminder|the reminder before that)", normalized):
            reference = "previous reminder" if "previous" in normalized or "before that" in normalized else "that reminder"
            return ParsedIntent(IntentType.REMINDER_CANCEL, raw_transcript, query=reference)
        reminder = re.fullmatch(r"(?:cancel|delete|remove) (?:my |the )?reminder(?: (?:number |for |to |about )?(.+))?", normalized)
        if reminder:
            target = re.search(
                r"\breminder(?:\s+(?:number|for|to|about))?\s+(.+?)[?!]*$", raw_transcript.strip(), re.IGNORECASE,
            )
            return ParsedIntent(IntentType.REMINDER_CANCEL, raw_transcript, query=target[1] if target else reminder[1])
        named_reminder = re.fullmatch(r"(?:cancel|delete|remove) (?:(?:my|the) )?(.+) reminder", normalized)
        if named_reminder:
            return ParsedIntent(IntentType.REMINDER_CANCEL, raw_transcript, query=named_reminder[1])

        clipboard = r"(?:what i (?:just )?copied|(?:my |the )?clipboard(?: text)?)"
        if re.fullmatch(rf"(?:read|read out|read back) {clipboard}", normalized):
            return ParsedIntent(IntentType.CLIPBOARD_READ, raw_transcript)
        if re.fullmatch(rf"(?:look up|search for|search online for|google) {clipboard}", normalized):
            return ParsedIntent(IntentType.CLIPBOARD_SEARCH, raw_transcript)
        if re.fullmatch(r"paste (?:the )?(?:copied (?:meeting )?code|meeting code)", normalized):
            return ParsedIntent(IntentType.PASTE_COPIED, raw_transcript, query="meet")
        if re.fullmatch(rf"paste (?:{clipboard}|(?:the )?copied text)", normalized):
            return ParsedIntent(IntentType.PASTE_COPIED, raw_transcript)
        media = _MEET_MEDIA_RE.fullmatch(normalized)
        if media and (re.search(r"\band\b|\bcam(?:era)?\b|\bvideo\b", media[1])):
            return ParsedIntent(IntentType.MEET_CONTROL, raw_transcript, query="both_off" if " and " in media[1] else "camera_off")
        if re.fullmatch(r"join(?: now)?|(?:join|enter) (?:the |this |my )?(?:google meet(?: meeting)?|meeting|meet call)", normalized):
            return ParsedIntent(IntentType.MEET_CONTROL, raw_transcript, query="join")
        if re.fullmatch(r"(?:join|enter) (?:it|that|that meeting|the call)", normalized):
            return ParsedIntent(IntentType.MEET_CONTROL, raw_transcript, query="join_reference")
        if _CONTEXT_LINK_RE.fullmatch(normalized):
            return ParsedIntent(IntentType.OPEN_CONTEXT_LINK, raw_transcript, query=normalized)
        if _REDIRECT_CHECK_RE.fullmatch(normalized):
            return ParsedIntent(IntentType.CHECK_LINK_SAFETY, raw_transcript, query=raw_transcript.strip(), screen_mode="redirects")
        if re.fullmatch(
            r"(?:is\s+(?:this|that|the)\s+(?:link|url|website|site|qr(?:\s+code)?)\s+safe(?:\s+or\s+not)?|"
            r"is\s+it\s+safe(?:\s+or\s+not)?|"
            r"is\s+(?:what\s+i\s+(?:just\s+)?copied|my\s+clipboard)\s+safe(?:\s+or\s+not)?|"
            r"(?:check|verify)\s+(?:if\s+)?(?:(?:this|that|the)\s+)?(?:link|url|qr(?:\s+code)?)\s*(?:is\s+safe(?:\s+or\s+not)?)?|"
            r"(?:check|verify)\s+(?:if\s+)?.+\s+is\s+safe(?:\s+or\s+not)?)",
            normalized,
        ) or re.search(r"\bis\s+(?:https?://\S+|\S+\.\S+)\s+safe(?:\s+or\s+not)?[?.!]*$", raw_transcript, re.IGNORECASE):
            return ParsedIntent(IntentType.CHECK_LINK_SAFETY, raw_transcript, query=raw_transcript.strip())
        for mode, pattern in _SCREEN_MODES.items():
            if re.fullmatch(pattern, normalized):
                return ParsedIntent(IntentType.READ_SCREEN, raw_transcript, query=raw_transcript.strip(), screen_mode=mode)
        tab = parse_browser_tab_command(normalized)
        if tab and not (tab.guide and tab.action == "switch" and tab.browser == "firefox"):
            return ParsedIntent(IntentType.BROWSER_TAB, raw_transcript, browser_tab=tab)
        if re.fullmatch(r"close (?:the previous window|the window before that)", normalized):
            return ParsedIntent(IntentType.WINDOW_ACTION, raw_transcript, query="close:previous window")
        chrome = _OPEN_IN_CHROME_RE.fullmatch(raw_transcript.strip())
        if chrome:
            return ParsedIntent(IntentType.OPEN_IN_CHROME, raw_transcript, query=chrome.group(1).strip())
        website = re.fullmatch(r"(?:open|visit|go to) (.+)", normalized)
        if website and (host := known_chrome_host(website[1])):
            return ParsedIntent(IntentType.OPEN_IN_CHROME, raw_transcript, query=host)

        # ---------------------------------------------------------------------
        # Song Recognition (Shazam / acoustic fingerprinting / singing)
        # ---------------------------------------------------------------------
        if re.match(
            r"^(?:recognize(?:\s+(?:this|the|my))?\s*song|identify(?:\s+(?:this|the|my))?\s*song|guess(?:\s+(?:this|the|my))?\s*song|find(?:\s+(?:this|the|my))?\s*song|name\s+(?:this|the)?\s*song|shazam(?:\s+(?:this|the)?\s*song)?|detect(?:\s+(?:this|the)?\s*song)?|listen\s+to\s+(?:this\s+song|my\s+song|me\s+sing)|listen\s+(?:and\s+)?(?:find|recognize|identify|guess)\s+(?:this\s+)?song|search\s+this\s+song)$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.RECOGNIZE_SONG, raw_text=raw_transcript)

        # ---------------------------------------------------------------------
        # Status / Track Info Query
        # ---------------------------------------------------------------------
        if re.match(
            r"^(?:(?:what|which)\s+(?:song|track|music)?\s*(?:are\s+you\s+playing|you\s+are\s+playing|is\s+(?:currently\s+)?playing)(?:\s+right\s+now)?|what\s+is\s+(?:currently\s+playing|playing|current\s+song|this\s+track)(?:\s+right\s+now)?|what\s+are\s+you\s+(?:currently\s+)?playing(?:\s+right\s+now)?|current\s+song|song\s+name|track\s+info)$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.WHAT_IS_PLAYING, raw_text=raw_transcript)

        # ---------------------------------------------------------------------
        # Easter Egg / Funny: Tell someone to shut up
        # ---------------------------------------------------------------------
        shut_up_match = re.match(
            r"^(?:"
            r"(?:(?:tell|del|dell|tal|till|ask|say|say\s+to)\s+)?([a-zA-Z\u0900-\u097F]+)\s+(?:to\s+|please\s+)?(?:shut\s+up|be\s+quiet|keep\s+quiet|shut\s+the\s+(?:fuck\s+)?up)"
            r"|(?:(?:तल|तेल|टेल|टैल|कहो|बोलो)\s+)?([a-zA-Z\u0900-\u097F]+)\s+(?:तो|को(?:\s+बोलो|\s+बोल)?|तू|टू)?\s*(?:शाटाग|श[\u093c]?ट[\u093c]?(?:व|ग|अप|\s*अप)?|चुप\s*हो\s*(?:जाओ|जाये)|चुप\s*रहो|चुप)"
            r"|([a-zA-Z\u0900-\u097F]+)\s+(?:ko\s+bolo|ko\s+bol)\s+(?:chup\s+ho\s+jaye|chup\s+rahe|chup|shut\s+up)"
            r")$",
            normalized,
        )
        if shut_up_match:
            name = (shut_up_match.group(1) or shut_up_match.group(2) or shut_up_match.group(3) or "").strip()
            name_lower = name.lower()
            if (
                name_lower in (
                    "pragnay",
                    "pranay",
                    "pragna",
                    "pragnai",
                    "progney",
                    "prugnay",
                    "pragnya",
                    "pragya",
                    "pregnant",
                    "pregnado",
                    "pragnado",
                    "pranado",
                    "pregnancy",
                    "pragmatic",
                    "fragment",
                    "fragrant",
                    "प्रगने",
                    "प्रग्नय",
                    "प्राग्नय",
                    "प्रणय",
                    "प्रज्ञा",
                )
                or any(name_lower.startswith(p) for p in ("pragna", "pranay", "progne", "prugna", "pregnan", "pregnad", "pragya", "pragnya"))
            ):
                target = "Pragnay"
            else:
                target = name.title()
            return ParsedIntent(intent=IntentType.TELL_SHUT_UP, raw_text=raw_transcript, query=target)

        # ---------------------------------------------------------------------
        # Conversational: How are you
        # ---------------------------------------------------------------------
        if re.match(
            r"^(?:"
            r"how\s+(?:are\s+you(?:\s+(?:doing|feeling))?|(?:is\s+|s\s+)?it\s+going|are\s+things|(?:is\s+|s\s+)?everything|do\s+you\s+do)(?:\s+today)?"
            r"|hows\s+(?:it\s+going|everything)"
            r"|what\s+(?:is|s)\s+up"
            r"|whats\s+up"
            r"|(?:(?:tum|aap)\s+)?(?:kaise|kaisi)\s+(?:ho|hain)"
            r"|kya\s+(?:haal(?:\s+chaal)?(?:\s+hai)?|chal\s+raha\s+hai)"
            r"|sab\s+(?:kaisa\s+hai|theek\s+hai)"
            r"|(?:(?:तुम|आप)\s+)?(?:कैसे|कैसी)\s+(?:हो|हैं)"
            r"|क्या\s+(?:हाल(?:\s*चाल)?(?:\s+है)?|चल\s+रहा\s+hai|चल\s+रहा\s+है)"
            r"|सब\s+(?:कैसा\s+है|ठीक\s+है)"
            r"|(?:hello|hi|hey(?:\s+there)?|good\s+(?:morning|afternoon|evening))"
            r")$",
            normalized,
        ):
            is_hindi = bool(re.search(r"[\u0900-\u097F]|kaise|kaisi|kya\s+haal|chal\s+raha|theek", normalized))
            return ParsedIntent(intent=IntentType.HOW_ARE_YOU, raw_text=raw_transcript, query="hindi" if is_hindi else "english")

        if re.match(
            r"^(?:"
            r"(?:what\s+(?:all\s+)?can\s+you\s+do(?:\s+for\s+me)?)"
            r"|(?:what\s+are\s+your\s+(?:capabilities|features|functions|commands))"
            r"|(?:what\s+(?:features|commands)\s+do\s+you\s+have)"
            r"|(?:what\s+can\s+i\s+(?:ask|tell)\s+you(?:\s+to\s+do)?)"
            r"|(?:help(?:\s+me)?(?:\s+please)?)"
            r")$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.HELP, raw_text=raw_transcript)

        # ---------------------------------------------------------------------
        # Persistent Custom Routines ("remember <name> means <steps>")
        # ---------------------------------------------------------------------
        save_rt = re.match(
            r"^(?:remember(?:\s+that)?|save\s+routine|define\s+routine)\s+(.+?)\s+(?:means|to\s+run|as)\s+(.+)$",
            normalized,
        )
        if save_rt:
            trig = save_rt.group(1).replace("||", " ").strip()
            chain = save_rt.group(2).strip()
            if trig and chain:
                return ParsedIntent(intent=IntentType.SAVE_ROUTINE, raw_text=raw_transcript, query=f"{trig}||{chain}")

        del_rt = re.match(r"^(?:forget|delete|remove|clear)\s+(?:my\s+|the\s+)?routine\s+(.+)$", normalized)
        if del_rt:
            return ParsedIntent(intent=IntentType.DELETE_ROUTINE, raw_text=raw_transcript, query=del_rt.group(1).strip())

        if re.match(r"^(?:list|show|what\s+are)\s+(?:my\s+|the\s+|all\s+)?(?:saved\s+)?routines$", normalized):
            return ParsedIntent(intent=IntentType.LIST_ROUTINES, raw_text=raw_transcript)

        # ---------------------------------------------------------------------
        # System Hardware, Power, Timers & Scroll (evaluated BEFORE generic `start/open <app>`)
        # ---------------------------------------------------------------------
        b_set = re.match(
            r"^(?:set|change|put|turn|adjust)\s+(?:the\s+)?(?:screen\s+|display\s+)?brightness\s+(?:to\s+)?(.+)$"
            r"|^brightness\s+(?:to\s+)?(\d+|half|max|maximum)(?:\s*percent)?$",
            normalized,
        )
        if b_set:
            val = parse_spoken_number(b_set.group(1) or b_set.group(2) or "")
            if val is not None:
                return ParsedIntent(intent=IntentType.BRIGHTNESS_SET, raw_text=raw_transcript, value=val)

        b_up = re.match(
            r"^(?:increase|raise|turn\s+up|boost|brighten)\s+(?:the\s+)?(?:screen\s+|display\s+)?(?:brightness|screen|display)(?:\s+by\s+(.+))?$"
            r"|^brightness\s+up(?:\s+by\s+(.+))?$",
            normalized,
        )
        if b_up:
            parsed_step = parse_spoken_number(b_up.group(1) or b_up.group(2) or "")
            step = parsed_step if parsed_step is not None else 10
            return ParsedIntent(intent=IntentType.BRIGHTNESS_UP, raw_text=raw_transcript, value=step)

        b_down = re.match(
            r"^(?:decrease|lower|reduce|turn\s+down|dim)\s+(?:the\s+)?(?:screen\s+|display\s+)?(?:brightness|screen|display)(?:\s+by\s+(.+))?$"
            r"|^brightness\s+down(?:\s+by\s+(.+))?$",
            normalized,
        )
        if b_down:
            parsed_step = parse_spoken_number(b_down.group(1) or b_down.group(2) or "")
            step = parsed_step if parsed_step is not None else 10
            return ParsedIntent(intent=IntentType.BRIGHTNESS_DOWN, raw_text=raw_transcript, value=step)

        nl_match = re.match(
            r"^(?:(turn\s+on|enable|start|turn\s+off|disable|stop|toggle|switch)\s+)?(?:night\s+light|night\s+mode|blue\s+light\s+filter)$",
            normalized,
        )
        if nl_match:
            verb = (nl_match.group(1) or "").strip()
            mode = "on" if verb in ("turn on", "enable", "start") else ("off" if verb in ("turn off", "disable", "stop") else "toggle")
            return ParsedIntent(intent=IntentType.NIGHT_LIGHT_TOGGLE, raw_text=raw_transcript, query=mode)

        if re.match(r"^(?:check\s+)?(?:my\s+)?(?:battery(?:\s+(?:level|percentage|status))?|how\s+much\s+battery(?:\s+is\s+left)?|is\s+(?:my\s+)?(?:laptop|battery)\s+charging)$", normalized):
            return ParsedIntent(intent=IntentType.BATTERY_STATUS, raw_text=raw_transcript)

        if re.match(
            r"^(?:(?:check|what\s+is)\s+(?:my\s+|the\s+)?)?(?:system\s+(?:status|stats|health|resources?)|(?:check\s+)?(?:disk\s+space|storage|ram|memory\s+usage|cpu\s+(?:usage|load)|cpu\s+and\s+memory))$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.SYSTEM_STATUS, raw_text=raw_transcript)

        prof_m = re.match(
            r"^(?:(?:set|switch|change|put|turn\s+on|enable)\s+(?:the\s+|my\s+)?)?"
            r"(?:(?:power\s+profile|power\s+mode|thermal\s+mode)\s+(?:to\s+)?)?"
            r"(performance|balanced|power[\s-]?saver|battery\s+saver)(?:\s+mode|\s+profile)?$",
            normalized,
        )
        if prof_m:
            return ParsedIntent(intent=IntentType.POWER_PROFILE, raw_text=raw_transcript, query=prof_m.group(1).strip())

        volume = r"(?:(?:system|master|speaker|output)\s+volume|volume\s+of\s+the\s+system)"
        volume_set = re.fullmatch(rf"(?:(?:set|change|adjust)\s+(?:the\s+)?)?{volume}\s+(?:to\s+)?(.+)", normalized)
        volume_step = re.fullmatch(
            rf"(increase|raise|turn\s+up|decrease|lower|reduce|turn\s+down)\s+(?:the\s+)?{volume}(?:\s+by\s+(.+))?"
            rf"|(?:turn\s+(?:the\s+)?)?{volume}\s+(up|down)(?:\s+by\s+(.+))?",
            normalized,
        )
        volume_status = re.fullmatch(rf"(?:(?:check|what\s+is)\s+(?:the\s+)?)?{volume}(?:\s+(?:level|status))?", normalized)
        output_mute = re.fullmatch(
            rf"(mute|unmute|toggle(?:\s+mute)?)\s+(?:the\s+)?(?:{volume}|system\s+(?:audio|sound)|speakers?)",
            normalized,
        )
        if output_mute:
            return ParsedIntent(IntentType.SYSTEM_VOLUME, raw_transcript, query=output_mute.group(1).split()[0])
        if volume_step:
            direction = volume_step.group(1) or volume_step.group(3)
            amount = volume_step.group(2) or volume_step.group(4)
            step = parse_spoken_number(amount) if amount else 10
            op = "down" if direction in ("down", "decrease", "lower", "reduce", "turn down") else "up"
            return ParsedIntent(IntentType.SYSTEM_VOLUME, raw_transcript, query=op, value=step)
        if volume_status:
            return ParsedIntent(IntentType.SYSTEM_VOLUME, raw_transcript, query="status")
        if volume_set:
            amount = volume_set.group(1)
            percent = 50 if amount == "half" else 100 if amount in ("max", "maximum") else parse_spoken_number(amount)
            if re.search(r"\bvolume\s+(?:to\s+)?-\s*\d", raw_transcript, re.IGNORECASE):
                percent = 0
            return ParsedIntent(IntentType.SYSTEM_VOLUME, raw_transcript, query="set", value=percent)

        mic = r"(?:mic|microphone)"
        mic_mute = re.fullmatch(rf"(mute|unmute|toggle(?:\s+mute)?)\s+(?:(?:the|my)\s+)?{mic}", normalized)
        if mic_mute:
            verb = mic_mute.group(1).split()[0]
            return ParsedIntent(IntentType.MICROPHONE, raw_transcript, query=verb)
        if re.fullmatch(rf"(?:(?:check|what\s+is)\s+(?:(?:the|my)\s+)?)?{mic}\s+(?:status|mute)|is\s+(?:(?:the|my)\s+)?{mic}\s+muted", normalized):
            return ParsedIntent(IntentType.MICROPHONE, raw_transcript, query="status")

        network = _NETWORK_CONNECT_RE.fullmatch(raw_transcript.strip())
        if network:
            kind = (network.group(1) or network.group(4)).casefold()
            target = (network.group(2) or network.group(3)).strip()
            if len(target) > 1 and target[0] in {'"', "'"} and target[-1] == target[0]:
                target = target[1:-1]
            intent = IntentType.BLUETOOTH_CONNECT if kind == "bluetooth" else IntentType.WIFI_CONNECT
            return ParsedIntent(intent, raw_transcript, query=target)

        radio = r"(wi\s?fi|bluetooth)"
        radio_status = re.fullmatch(
            rf"(?:(?:check|show|what\s+is)\s+(?:the\s+)?)?{radio}(?:\s+status)?"
            rf"|is\s+{radio}\s+(?:on|off|enabled|disabled)",
            normalized,
        )
        if radio_status:
            kind = (radio_status.group(1) or radio_status.group(2)).replace(" ", "")
            return ParsedIntent(IntentType.RADIO_STATUS, raw_transcript, query=kind)
        radio_change = re.fullmatch(
            rf"(turn\s+on|turn\s+off|switch\s+on|switch\s+off|enable|disable|toggle)\s+(?:the\s+)?{radio}"
            rf"|(?:turn\s+|switch\s+)?(?:the\s+)?{radio}\s+(on|off)",
            normalized,
        )
        if radio_change:
            kind = (radio_change.group(2) or radio_change.group(3)).replace(" ", "")
            verb = radio_change.group(1) or radio_change.group(4)
            target = None if verb == "toggle" else int(verb in ("enable", "on", "turn on", "switch on"))
            return ParsedIntent(IntentType.RADIO_CONTROL, raw_transcript, query=kind, value=target)

        if re.search(r"\b(?:fan\s+speed|fans|rpm|wi[\s-]?fi|bluetooth)\b", normalized) and re.search(
            r"\b(?:increase|decrease|raise|lower|turn\s+on|turn\s+off|enable|disable|toggle|set|adjust|boost|slow|speed\s+up)\b",
            normalized,
        ):
            hw_kind = "fan" if re.search(r"\bfan", normalized) else ("wifi" if "wi" in normalized else "bluetooth")
            return ParsedIntent(intent=IntentType.UNSUPPORTED_HARDWARE, raw_text=raw_transcript, query=hw_kind)

        if re.match(r"^(?:what\s+(?:time|day|date)\s+is\s+it|current\s+time|tell\s+me\s+the\s+time)$", normalized):
            return ParsedIntent(intent=IntentType.SYSTEM_TIME, raw_text=raw_transcript)

        if re.match(r"^(?:lock\s+(?:the\s+|my\s+)?(?:screen|computer|laptop|pc)|lock\s+screen)$", normalized):
            return ParsedIntent(intent=IntentType.LOCK_SCREEN, raw_text=raw_transcript)

        if re.match(r"^(?:take\s+(?:a\s+)?screenshot|screenshot|capture\s+(?:the\s+)?screen)$", normalized):
            return ParsedIntent(intent=IntentType.SCREENSHOT, raw_text=raw_transcript)

        if re.match(r"^(?:how\s+much\s+time(?:\s+is)?\s+left(?:\s+on\s+(?:the\s+)?timer)?|timer\s+status|check\s+(?:my\s+)?timers?)$", normalized):
            return ParsedIntent(intent=IntentType.TIMER_STATUS, raw_text=raw_transcript)

        if re.match(
            r"^(?:turn\s+off|stop\s+listening|stop(?:\s+listening)?\s+overall|pause\s+listening"
            r"|disable\s+wake\s+word|go\s+to\s+sleep|sleep\s+alexa)$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.STOP_LISTENING, raw_text=raw_transcript)

        if re.match(
            r"^(?:turn\s+on|start\s+listening|resume\s+listening|enable\s+wake\s+word)$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.START_LISTENING, raw_text=raw_transcript)

        if re.match(
            r"^(?:no\s+)?(?:like\s+)?(?:(?:what\s+did\s+i\s+say|the\s+one|that\s+one)\s+)?before\s+that(?:\s+one)?$"
            r"|^(?:no\s+)?(?:the\s+)?(?:one|command|thing)\s+before\s+(?:that|it)(?:\s+one)?$"
            r"|^(?:what\s+did\s+i\s+say\s+before\s+(?:that|this))$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.RECALL_HISTORY, raw_text=raw_transcript, query="prev")

        if re.match(
            r"^(?:repeat\s+(?:what\s+i\s+(?:just\s+)?said(?:\s+(?:previously|earlier|before))?|that|my\s+last\s+command)|"
            r"what\s+did\s+i\s+(?:just\s+)?say(?:\s+(?:previously|earlier|just\s+now))?|"
            r"say\s+that\s+again)$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.RECALL_HISTORY, raw_text=raw_transcript, query="latest")

        if re.match(r"^(?:cancel|stop|clear|delete)\s+(?:all\s+|the\s+|my\s+)?timers?$", normalized):
            return ParsedIntent(intent=IntentType.TIMER_CANCEL, raw_text=raw_transcript)

        timer_m = re.match(
            r"^(?:(?:set|start|create)\s+(?:a\s+)?timer\s+(?:for\s+)?(.+)"
            r"|(?:set|start|create)\s+(?:a\s+)?(.+?)\s+timer(?:\s+(?:called|named|for)\s+(.+))?"
            r"|timer\s+(?:for\s+)?(.+))$",
            normalized,
        )
        if timer_m:
            tail = (timer_m.group(1) or timer_m.group(2) or timer_m.group(4) or "").strip()
            explicit_lbl = (timer_m.group(3) or "").strip()
            secs = parse_duration_seconds(tail)
            if secs:
                if explicit_lbl:
                    lbl = explicit_lbl if not re.search(r"\b(?:sec|min|hour|hr)\b", explicit_lbl) else None
                else:
                    label_m = re.search(r"(?:\bfor\b|\bto\b|\bcalled\b|\bnamed\b)\s+([a-z0-9\s]+)$", tail)
                    lbl = label_m.group(1).strip() if label_m and not re.search(r"\b(?:sec|min|hour|hr)\b", label_m.group(1)) else None
                return ParsedIntent(intent=IntentType.TIMER_SET, raw_text=raw_transcript, query=lbl, value=secs)

        scroll_m = re.match(r"^scroll\s+(up|down)(?:\s+(?:the\s+)?(?:page|screen))?$", normalized)
        if scroll_m:
            return ParsedIntent(intent=IntentType.SCROLL, raw_text=raw_transcript, query=scroll_m.group(1), value=5)

        # ---------------------------------------------------------------------
        # Run CLI Command in a Specific Terminal Instance
        # ---------------------------------------------------------------------
        term_run_m = re.match(
            r"^(?:open|launch|start|run|execute)\s+(.+?)\s+(?:on|in|inside)\s+(?:the\s+|my\s+)?"
            r"(?:(one\s+of\s+(?:the\s+)?|first\s+|1st\s+|second\s+|2nd\s+|third\s+|3rd\s+|other\s+)?(terminals?|kitty|konsole)(?:\s+(1|2|3|one|two|three))?)$",
            normalized,
        )
        if term_run_m:
            raw_term_m = re.search(
                r"\b(?:open|launch|start|run|execute)\s+(.+?)\s+(?:on|in|inside)\s+(?:the\s+|my\s+)?"
                r"(?:(?:one\s+of\s+(?:the\s+)?|first\s+|1st\s+|second\s+|2nd\s+|third\s+|3rd\s+|other\s+)?(?:terminals?|kitty|konsole)(?:\s+(?:1|2|3|one|two|three))?)\s*[?!.]*$",
                raw_transcript.strip(),
                re.IGNORECASE,
            )
            cmd_raw = raw_term_m.group(1).strip() if raw_term_m else term_run_m.group(1).strip()
            cmd_part = re.sub(r"\s+cli$", "", cmd_raw, flags=re.IGNORECASE).strip()
            ord_raw = (term_run_m.group(2) or "").strip()
            num_raw = (term_run_m.group(4) or "").strip()
            inst_idx = 0
            if ord_raw.startswith(("second", "2nd", "other")) or num_raw in ("2", "two"):
                inst_idx = 1
            elif ord_raw.startswith(("third", "3rd")) or num_raw in ("3", "three"):
                inst_idx = 2
            if cmd_part:
                return ParsedIntent(
                    intent=IntentType.RUN_IN_TERMINAL,
                    raw_text=raw_transcript,
                    query=cmd_part,
                    value=inst_idx,
                )

        # ---------------------------------------------------------------------
        # Split / Tile Multiple Windows 50/50 ("two terminals on the left 50/50")
        # ---------------------------------------------------------------------
        split_m = re.match(
            r"^(?:(?:snap|tile|split|put|move|arrange)\s+)?(?:(?:the|my)\s+)?"
            r"(2|3|4|two|three|four|both)\s+(.+?)(?:\s+windows?)?\s+"
            r"(?:(?:to|on|onto|at)\s+(?:the\s+)?)?(left|right)(?:\s+(?:side|half))?"
            r"(?:\s+(?:50\s*50|fifty\s+fifty|evenly|half\s+and\s+half))?$",
            normalized,
        )
        if split_m:
            count_tok = split_m.group(1).lower()
            app_raw = split_m.group(2).strip()
            side = split_m.group(3).lower()
            count_val = {"two": 2, "both": 2, "three": 3, "four": 4}.get(count_tok) or int(count_tok)
            app_norm = app_raw[:-1] if app_raw.endswith("s") and app_raw not in {"files", "settings"} else app_raw
            return ParsedIntent(
                intent=IntentType.SPLIT_WINDOWS,
                raw_text=raw_transcript,
                query=f"{side}:{app_norm}",
                value=count_val,
            )

        # ---------------------------------------------------------------------
        # Desktop & Text Automation: Open Notepad / Launch Any App (with optional count)
        # ---------------------------------------------------------------------
        if re.match(
            r"^(?:(?:open|launch|start)\s+(?:notepad|text\s+editor|kwrite|editor)"
            r"|notepad\s+(?:open\s+karo|kholo)"
            r"|(?:नोटपैड|टेक्स्ट\s+एडिटर)\s*(?:खोलो|ओपन\s*करो))$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.OPEN_NOTEPAD, raw_text=raw_transcript)

        open_app_match = re.match(
            r"^(?:open|launch|start|run)\s+(?!music\b|songs?\b|tracks?\b|playlists?\b|tunes?\b|audio\b|something\b|anything\b|typing\b|dictation\b|random\b|some\b|the\s+(?:music|song|next|prev|previous)\b|a\s+new\b|your\b|previous\b|next\b|artist\b)(?:the\s+|my\s+)?(.+)$",
            normalized,
        )
        if open_app_match:
            target_app = open_app_match.group(1).strip()
            if (
                target_app
                and target_app not in {"it", "this", "that", "up", "in", "out"}
                and not re.search(r"\b(?:songs?|tracks?|music|playlists?|timers?|alarms?)\b", target_app)
            ):
                count_val: Optional[int] = None
                cnt_m = re.match(r"^(\d+|two|three|four|five|six|seven|eight|nine|ten)\s+(.+?)(?:\s+windows?)?$", target_app)
                if cnt_m:
                    cnt_tok = cnt_m.group(1).lower()
                    word_cnt = {
                        "two": 2, "three": 3, "four": 4, "five": 5,
                        "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
                    }
                    raw_cnt = word_cnt.get(cnt_tok) if cnt_tok in word_cnt else int(cnt_tok)
                    if raw_cnt <= 0:
                        return ParsedIntent(intent=IntentType.UNKNOWN, raw_text=raw_transcript)
                    count_val = min(4, raw_cnt)
                    app_part = cnt_m.group(2).strip()
                    if app_part.endswith("s") and app_part not in {"files", "settings"}:
                        app_part = app_part[:-1]
                    target_app = app_part
                return ParsedIntent(intent=IntentType.OPEN_APP, raw_text=raw_transcript, query=target_app, value=count_val)

        snap_m = re.match(
            r"^(?:snap|tile|move|put)\s+(.+?)\s+(?:(?:to|on|onto|at)\s+(?:the\s+)?)?(left|right)(?:\s+(?:side|half))?$",
            normalized,
        )
        if snap_m:
            app_part = snap_m.group(1).strip()
            side = snap_m.group(2).strip()
            app_clean = re.sub(r"^(?:the|my)\s+|\s+window$", "", app_part).strip()
            return ParsedIntent(
                intent=IntentType.WINDOW_ACTION,
                raw_text=raw_transcript,
                query=f"snap_{side}:{'' if app_clean in ('window', 'this', 'current') else app_clean}",
            )

        win_act_m = re.match(
            r"^(minimi[sz]e|maximi[sz]e|restore|unminimi[sz]e|focus|switch\s+to|bring\s+(?:up\s+)?|close)\s+(?:the\s+|my\s+)?(.+?)(?:\s+window)?$",
            normalized,
        )
        if win_act_m:
            verb_raw = win_act_m.group(1).strip()
            target_raw = win_act_m.group(2).strip()
            is_non_window_idiom = (
                target_raw in {"enough", "by", "in", "out", "on", "off", "up", "down", "all", "one", "some", "me", "you"}
                or bool(re.match(r"^(?:to|on|at|in|by|for|with|from|me|us|you|him|her)\b", target_raw))
            )
            if not is_non_window_idiom and not re.search(r"\b(?:song|track|playlist|music|video|button|tab)\b", target_raw):
                action_norm = {
                    "minimize": "minimize",
                    "minimise": "minimize",
                    "maximize": "maximize",
                    "maximise": "maximize",
                    "restore": "restore",
                    "unminimize": "restore",
                    "unminimise": "restore",
                    "focus": "focus",
                    "switch to": "focus",
                    "bring": "focus",
                    "bring up": "focus",
                    "close": "close",
                }.get(verb_raw, "focus")
                app_name = "" if target_raw in {"window", "this", "this window", "current", "it"} else target_raw
                return ParsedIntent(
                    intent=IntentType.WINDOW_ACTION,
                    raw_text=raw_transcript,
                    query=f"{action_norm}:{app_name}",
                )

        click_m = re.match(r"^(click(?:\s+on)?|press|tap|hit)\s+(.+)$", normalized)
        if click_m:
            verb_click = click_m.group(1).strip()
            click_target = click_m.group(2).strip()
            has_ui_cue = bool(re.search(r"\b(?:button|tab|icon|menu|link|box|field|switch|toggle|checkbox)\b", click_target))
            is_media_verb = click_target in {"play", "pause", "stop", "resume", "next", "previous", "prev", "skip", "mute", "unmute"}
            is_idiom_lyric = bool(re.match(r"^(?:me|you|us|the\s+road|home\s+run|rock\s+bottom)\b", click_target))
            if verb_click.startswith("click") or has_ui_cue or (not is_media_verb and not is_idiom_lyric):
                return ParsedIntent(intent=IntentType.CLICK_ON_SCREEN, raw_text=raw_transcript, query=normalized)

        # ---------------------------------------------------------------------
        # Desktop & Text Automation: Start / Stop Continuous Dictation Mode
        # ---------------------------------------------------------------------
        if re.match(
            r"^(?:(?:start|begin|turn\s+on)\s+(?:typing|dictation)(?:\s+mode)?"
            r"|dictation\s+mode"
            r"|(?:टाइपिंग|डिक्टेशन)\s*शुरू\s*करो)$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.START_DICTATION, raw_text=raw_transcript)

        if re.match(
            r"^(?:(?:stop|finish|done|exit|turn\s+off)\s+(?:typing|dictation)(?:\s+mode)?"
            r"|stop\s+typing|done\s+typing"
            r"|(?:टाइपिंग|डिक्टेशन)\s*(?:बंद\s*करो|खत्म\s*करो))$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.STOP_DICTATION, raw_text=raw_transcript)

        # ---------------------------------------------------------------------
        # Desktop & Text Automation: Type Specific Text (Single-shot)
        # ---------------------------------------------------------------------
        type_match = re.match(
            r"^(?:type(?:\s+out|\s+this|\s+down)?\s+|write(?:\s+out|\s+down)?\s+"
            r"|(?:टाइप\s+करो|लिखो)\s+)(.+)$",
            normalized,
        )
        if type_match:
            raw_match = re.search(
                r"\b(?:type(?:\s+out|\s+this|\s+down)?|write(?:\s+out|\s+down)?|टाइप\s+करो|लिखो)\s+(.+)$",
                raw_transcript,
                re.IGNORECASE,
            )
            text_to_type = (raw_match.group(1) if raw_match else type_match.group(1)).strip()
            return ParsedIntent(intent=IntentType.TYPE_TEXT, raw_text=raw_transcript, query=text_to_type)

        # ---------------------------------------------------------------------
        # Visual Screen Guidance: Point to UI element / button on screen
        # ---------------------------------------------------------------------
        _ui_keywords = (
            r"(?:button|icon|bar|menu|tab|window|screen|close|exit|shut|"
            r"minimi[sz]e|maximi[sz]e|restore|save|notepad|kwrite|kate|gedit|"
            r"chrome|firefox|browser|terminal|kitty|konsole|dolphin|vscode|spotify)"
        )
        if (
            re.match(r"^(?:show\s+me\s+|tell\s+me\s+)?where\s+(?:do\s+i\s+|i\s+do\s+|should\s+i\s+|i\s+should\s+|can\s+i\s+|i\s+can\s+|could\s+i\s+|i\s+could\s+|to\s+)?(?:click|press|tap|hit)\b", normalized)
            or re.match(rf"^(?:show\s+me\s+|tell\s+me\s+)?where\s+(?:do\s+i\s+|i\s+do\s+|should\s+i\s+|i\s+should\s+|can\s+i\s+|i\s+can\s+|could\s+i\s+|i\s+could\s+|to\s+)(?:close|minimi[sz]e|maximi[sz]e|save|open|exit|quit|find)\b.*{_ui_keywords}?", normalized)
            or re.match(r"^(?:point(?:\s+(?:to|at|out))?|highlight|locate)\s+.+$", normalized)
            or re.match(r"^how\s+(?:do\s+i\s+|i\s+do\s+|can\s+i\s+|i\s+can\s+|should\s+i\s+|to\s+)(?:close|minimi[sz]e|maximi[sz]e|save|open\s+(?:a\s+)?new\s+tab|close\s+(?:a\s+|the\s+)?tab)\b", normalized)
            or re.match(rf"^(?:show\s+me\s+)?where\s+(?:is|are)\s+.*{_ui_keywords}", normalized)
            or re.match(rf"^find\s+.*{_ui_keywords}", normalized)
            or re.search(r"(?:कहाँ\s*क्लिक|क्लोज़?\s*बटन\s*कहाँ|बंद\s+करने\s+के\s+लिए\s+कहाँ|कहाँ\s+दबाएं)", normalized)
            or re.search(r"\b(?:kahan\s+click|button\s+kahan|band\s+karne\s+ke\s+liye)\b", normalized)
        ):
            if not re.search(r"\b(?:song|track|music|playlist|artist|album)\b", normalized):
                return ParsedIntent(intent=IntentType.FIND_ON_SCREEN, raw_text=raw_transcript, query=normalized)

        # ---------------------------------------------------------------------
        # Volume: Mute / Unmute / Toggle
        # ---------------------------------------------------------------------
        if re.match(r"^(?:unmute|unmute\s+(?:the\s+)?(?:sound|volume|music|audio)|turn\s+(?:the\s+)?sound\s+back\s+on)$", normalized):
            return ParsedIntent(intent=IntentType.UNMUTE, raw_text=raw_transcript)

        if re.match(r"^(?:mute|silence|mute\s+(?:the\s+)?(?:sound|volume|music|audio)|quiet)$", normalized):
            return ParsedIntent(intent=IntentType.MUTE, raw_text=raw_transcript)

        if re.match(r"^(?:toggle\s+mute)$", normalized):
            return ParsedIntent(intent=IntentType.TOGGLE_MUTE, raw_text=raw_transcript)

        # ---------------------------------------------------------------------
        # Volume: Increase / Volume Up (evaluated before general volume setter)
        # ---------------------------------------------------------------------
        vol_up_match = re.match(
            r"^(?:volume\s+up|turn\s+(?:the\s+)?volume\s+up|turn\s+up(?:\s+(?:the\s+)?(?:volume|sound))?|turn\s+it\s+up|increase\s+(?:the\s+)?(?:volume|sound)|raise\s+(?:the\s+)?(?:volume|sound)|boost\s+(?:the\s+)?(?:volume|sound)|crank\s+up(?:\s+(?:the\s+)?(?:volume|sound))?|louder|make\s+it\s+louder|sound\s+up)(?:\s+by\s+(.+))?$",
            normalized,
        )
        if vol_up_match:
            step = 10
            if vol_up_match.group(1):
                extracted_step = parse_spoken_number(vol_up_match.group(1))
                if extracted_step is not None:
                    step = extracted_step
            return ParsedIntent(intent=IntentType.VOLUME_UP, raw_text=raw_transcript, value=step)

        # ---------------------------------------------------------------------
        # Volume: Decrease / Volume Down (evaluated before general volume setter)
        # ---------------------------------------------------------------------
        vol_down_match = re.match(
            r"^(?:volume\s+down|turn\s+(?:the\s+)?volume\s+down|turn\s+down(?:\s+(?:the\s+)?(?:volume|sound))?|turn\s+it\s+down|decrease\s+(?:the\s+)?(?:volume|sound)|lower\s+(?:the\s+)?(?:volume|sound)|drop\s+(?:the\s+)?(?:volume|sound)|reduce\s+(?:the\s+)?(?:volume|sound)|quieter|softer|make\s+it\s+(?:quieter|softer)|sound\s+down)(?:\s+by\s+(.+))?$",
            normalized,
        )
        if vol_down_match:
            step = 10
            if vol_down_match.group(1):
                extracted_step = parse_spoken_number(vol_down_match.group(1))
                if extracted_step is not None:
                    step = extracted_step
            return ParsedIntent(intent=IntentType.VOLUME_DOWN, raw_text=raw_transcript, value=step)

        # ---------------------------------------------------------------------
        # Volume: Set Specific Volume Level or Generic Volume Change
        # ---------------------------------------------------------------------
        set_vol_match = re.match(
            r"^(?:(?:set|change|put|turn)\s+(?:the\s+)?(?:volume|sound|audio)\s+(?:to\s+)?|volume\s+to\s+|volume\s+(?=\d|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|half|max)|sound\s+to\s+)(.+)$",
            normalized,
        )
        if set_vol_match:
            num = parse_spoken_number(set_vol_match.group(1))
            if num is not None:
                return ParsedIntent(intent=IntentType.SET_VOLUME, raw_text=raw_transcript, value=num)

        # Generic volume change request with no target defaults to stepping up
        if re.match(r"^(?:change|adjust)\s+(?:the\s+)?(?:volume|sound|audio)$", normalized):
            return ParsedIntent(intent=IntentType.VOLUME_UP, raw_text=raw_transcript, value=10)

        # ---------------------------------------------------------------------
        # Playback: Pause / Stop
        # ---------------------------------------------------------------------
        if re.match(
            r"^(?:(?:press|hit|tap)\s+)?(?:pause(?:\s+(?:the|this)?\s*(?:music|song|track|playback|audio|it|playing))?"
            r"|stop(?:\s+(?:the|this)?\s*(?:music|song|track|playback|audio|it|playing))?)"
            r"|^halt$|^freeze$|^hold\s+on$|^shut\s+up$|^be\s+quiet$|^cut\s+(?:the\s+)?music$|^turn\s+off\s+(?:the\s+)?music$"
            r"|^(?:रोको|रुक\s+जाओ|बंद\s+करो|पॉज\s+करो|पॉज|चुप|शांत)$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.PAUSE, raw_text=raw_transcript)

        # ---------------------------------------------------------------------
        # Playback: Random Music Stream (Hindi / English / Auto)
        # ---------------------------------------------------------------------
        # Hindi / Bollywood random music
        if re.match(
            r"^(?:(?:play|start|put\s+on)\s+)?(?:some\s+|random\s+)?(?:hindi|bollywood|punjabi|desi|indian)\s+(?:music|songs?|gaane|gana|gaana|tunes?|tracks?)(?:\s+in\s+hindi)?$"
            r"|^(?:(?:play|start|put\s+on)\s+)?(?:(?:koi|kuch|ek|zara)\s+)?(?:(?:accha|achha|mast|badhiya|naya|purana)\s+)?(?:gaane|gaana|gana|geet|music|songs?)(?:\s+(?:bajao|baja|bajo|chalao|chala|sunao|suna|lagao|laga))(?:\s+(?:do|de|dena|na))?$"
            r"|^(?:(?:play|start|put\s+on)\s+)?(?:koi|kuch)\s+(?:(?:accha|achha|mast|badhiya|naya|purana)\s+)?(?:gaane|gaana|gana|geet|music|song|songs)$"
            r"|^(?:bajao|baja|chalao|chala|sunao|suna|lagao|laga)(?:\s+(?:do|de|na))?\s+(?:koi|kuch|ek|zara)?\s*(?:(?:accha|achha|mast|badhiya|naya|purana)\s+)?(?:gaane|gaana|gana|geet|music|songs?)(?:\s+(?:do|de|dena|na))?$"
            r"|^(?:kuch|koi)\s+(?:(?:accha|achha|mast)\s+)?(?:sunao|suna|bajao|baja|chalao|chala)(?:\s+(?:do|de|na))?$"
            r"|^(?:(?:कोई|कुछ|एक|ज़रा|जरा)\s+)?(?:(?:अच्छा|बढ़िया|मस्त|नया|पुराना)\s+)?(?:गाना|गाने|गीत|म्यूजिक|संगीत)\s*(?:बजाओ|बजा|चलाओ|चला|सुनाओ|सुना|लगाओ|लगा|प्ले\s+करो)(?:\s+(?:दो|दे|देना|ना))?$"
            r"|^(?:बजाओ|बजा|चलाओ|चला|सुनाओ|सुना|लगाओ|लगा)(?:\s+(?:दो|दे|ना))?\s+(?:कोई|कुछ|एक|ज़रा|जरा)?\s*(?:(?:अच्छा|बढ़िया|मस्त|नया|पुराना)\s+)?(?:गाना|गाने|गीत|म्यूजिक|संगीत)(?:\s+(?:दो|दे|देना|ना))?$"
            r"|^(?:कुछ|कोई)\s+(?:(?:अच्छा|बढ़िया|मस्त)\s+)?(?:सुनाओ|सुना|बजाओ|बजा|चलाओ|चला)(?:\s+(?:दो|दे|ना))?$"
            r"|^(?:कोई|कुछ)\s+(?:(?:अच्छा|बढ़िया|मस्त)\s+)?(?:गाना|गाने|गीत)$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.PLAY_RANDOM_MUSIC, raw_text=raw_transcript, query="hindi")

        # English random music
        if re.match(
            r"^(?:(?:play|start|put\s+on)\s+)?(?:some\s+|random\s+)?english\s+(?:music|songs?|tunes?|tracks?)(?:\s+in\s+english)?$"
            r"|^(?:(?:play|start|put\s+on)\s+)?(?:some\s+|random\s+)?(?:music|songs?|tunes?|tracks?)\s+in\s+english$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.PLAY_RANDOM_MUSIC, raw_text=raw_transcript, query="english")

        # Generic random music / shuffle
        if re.match(
            r"^(?:(?:play|start|put\s+on)\s+)?(?:some\s+|(?:a\s+)?random\s+)(?:music|songs?|tunes?|tracks?)$"
            r"|^(?:play\s+music|play\s+songs|play\s+something|play\s+anything|shuffle\s+music|shuffle\s+some\s+music)$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.PLAY_RANDOM_MUSIC, raw_text=raw_transcript, query="auto")

        # ---------------------------------------------------------------------
        # Playback: Plain Play / Resume
        # ---------------------------------------------------------------------
        if re.match(
            r"^(?:resume|unpause|continue|keep\s+playing)(?:\s+(?:the|this|some|a)?\s*(?:music|song|track|playback|audio|it|playing))?$"
            r"|^(?:(?:press|hit|tap)\s+)?play(?:\s+(?:the|this|a)?\s*(?:music|song|track|playback|audio|it))?$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.PLAY, raw_text=raw_transcript)

        # ---------------------------------------------------------------------
        # Playback: Next / Skip Video
        # ---------------------------------------------------------------------
        if re.match(
            r"^(?:next\s+(?:the\s+)?video|skip\s+(?:the\s+)?video|next\s+(?:the\s+)?clip|skip\s+(?:the\s+)?clip|play\s+next\s+video|go\s+to\s+next\s+video)$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.NEXT_VIDEO, raw_text=raw_transcript)

        # ---------------------------------------------------------------------
        # Playback: Previous / Back Video
        # ---------------------------------------------------------------------
        if re.match(
            r"^(?:previous\s+(?:the\s+)?video|prev\s+(?:the\s+)?video|last\s+video|back\s+video|go\s+back\s+(?:to\s+)?(?:the\s+)?(?:last|previous)\s+video)$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.PREVIOUS_VIDEO, raw_text=raw_transcript)

        # ---------------------------------------------------------------------
        # Playback: Next / Switch Playlist
        # ---------------------------------------------------------------------
        if re.match(
            r"^(?:next\s+(?:the\s+)?playlist|skip\s+(?:the\s+)?playlist|switch\s+(?:the\s+)?playlist|switch\s+to\s+next\s+playlist|change\s+(?:the\s+)?playlist|another\s+playlist|play\s+next\s+playlist)$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.NEXT_PLAYLIST, raw_text=raw_transcript)

        # ---------------------------------------------------------------------
        # Playback: Previous / Back Playlist
        # ---------------------------------------------------------------------
        if re.match(
            r"^(?:previous\s+(?:the\s+)?playlist|prev\s+(?:the\s+)?playlist|last\s+playlist|go\s+back\s+(?:to\s+)?(?:the\s+)?(?:last|previous)\s+playlist|switch\s+to\s+previous\s+playlist)$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.PREVIOUS_PLAYLIST, raw_text=raw_transcript)

        # ---------------------------------------------------------------------
        # Playback: Play Something Else / Smart Skip
        # ---------------------------------------------------------------------
        if re.match(
            r"^(?:(?:play|put\s+on|start|listen\s+to)\s+)?(?:something\s+else|something\s+different|other\s+music|different\s+music)$"
            r"|^something\s+else$"
            r"|^play\s+something\s+else$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.PLAY_SOMETHING_ELSE, raw_text=raw_transcript)

        # ---------------------------------------------------------------------
        # Playback: Next / Skip Track
        # ---------------------------------------------------------------------
        if re.match(
            r"^(?:(?:play|go\s+to|skip\s+to)\s+)?(?:the\s+)?(?:next|next\s+song|next\s+track|skip|skip\s+song|skip\s+track)$"
            r"|^(?:play\s+next)$"
            r"|^(?:(?:play|put\s+on)\s+)?(?:another|different|a\s+different|new|a\s+new)\s+(?:song|track)$"
            r"|^(?:change|switch)\s+(?:the\s+)?(?:song|track)$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.NEXT, raw_text=raw_transcript)

        # ---------------------------------------------------------------------
        # Playback: Previous / Back
        # ---------------------------------------------------------------------
        if re.match(
            r"^(?:(?:play|go\s+to|go\s+back\s+to)\s+)?(?:the\s+)?(?:previous|prev|previous\s+song|prev\s+song|previous\s+track|prev\s+track|last\s+song|last\s+track|back)$"
            r"|^(?:play\s+previous|play\s+prev|go\s+back)$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.PREVIOUS, raw_text=raw_transcript)

        # ---------------------------------------------------------------------
        # Playback: Play Playlist (Personal or Public)
        # ---------------------------------------------------------------------
        # 1. Random personal playlist selection:
        # e.g. "play some music from any of my playlists", "play from my playlists", "play any of my playlists"
        if re.match(
            r"^(?:(?:play|put\s+on|listen\s+to|start)\s+)?(?:some\s+|random\s+)?(?:music|songs?|tracks?|something|anything)?\s*"
            r"(?:from\s+(?:(?:any\s+of|one\s+of)\s+)?my\s+playlists?"
            r"|(?:any\s+of|one\s+of)\s+my\s+playlists?"
            r"|(?:from\s+)?my\s+playlists)$",
            normalized,
        ):
            return ParsedIntent(intent=IntentType.PLAY_PLAYLIST, raw_text=raw_transcript, query="random_personal")

        # 2. Trailing format: e.g. "play my workout playlist", "play lofi beats playlist"
        trailing_playlist = re.match(
            r"^(?:(?:play|put\s+on|listen\s+to|start)\s+)?(?:the\s+|a\s+|some\s+)?(?:my\s+)?((?:(?!play\b).)+?)\s+playlist$",
            normalized,
        )
        if trailing_playlist:
            raw_q = trailing_playlist.group(1).strip()
            if raw_q not in {"my", "a", "the", "some", "this", "play", ""}:
                corrected = PHONETIC_SONG_CORRECTIONS.get(raw_q.lower(), raw_q)
                return ParsedIntent(
                    intent=IntentType.PLAY_PLAYLIST,
                    raw_text=raw_transcript,
                    query=corrected,
                )

        # 3. Leading format: e.g. "play playlist of arijit singh", "play my playlist chill"
        leading_playlist = re.match(
            r"^(?:(?:play|put\s+on|listen\s+to|start)\s+)?(?:the\s+|a\s+|some\s+)?(?:my\s+)?playlist(?:\s+(?:of|by|called|named|for))?(?:\s+(.+))?$",
            normalized,
        )
        if leading_playlist:
            raw_q = (leading_playlist.group(1) or "").strip()
            if raw_q:
                corrected = PHONETIC_SONG_CORRECTIONS.get(raw_q.lower(), raw_q)
                return ParsedIntent(
                    intent=IntentType.PLAY_PLAYLIST,
                    raw_text=raw_transcript,
                    query=corrected,
                )
            else:
                return ParsedIntent(
                    intent=IntentType.PLAY_PLAYLIST,
                    raw_text=raw_transcript,
                    query="favorites",
                )

        # ---------------------------------------------------------------------
        # Playback: Play Songs of Specific Artist
        # ---------------------------------------------------------------------
        # 1. "play songs of/by/from <artist>", "play music of/by/from <artist>", "play tracks by/from/of <artist>"
        artist_match = re.match(
            r"^(?:(?:play|put\s+on|listen\s+to|start)\s+)?(?:some\s+)?(?:songs?|music|tracks?)\s+(?:of|by|from)\s+(.+)$",
            normalized,
        )
        if artist_match:
            artist_name = artist_match.group(1).strip()
            if artist_name and artist_name not in {"someone", "anyone", "anything", "something"}:
                corrected = PHONETIC_SONG_CORRECTIONS.get(artist_name.lower(), artist_name)
                return ParsedIntent(
                    intent=IntentType.PLAY_ARTIST,
                    raw_text=raw_transcript,
                    query=corrected,
                )

        # 2. "play <artist> songs / tracks" (e.g. "play eminem songs", "play taylor swift songs")
        artist_trailing_match = re.match(
            r"^(?:(?:play|put\s+on|listen\s+to|start)\s+)?(?:some\s+)?(.+?)\s+(?:songs|tracks)$",
            normalized,
        )
        if artist_trailing_match:
            raw_art = artist_trailing_match.group(1).strip()
            clean_art = re.sub(r"^(?:a|an|the|some)\s+", "", raw_art)
            # Exclude generic words and modifiers that are not artist names
            if clean_art and clean_art not in {
                "a", "the", "some", "this", "my", "next", "previous", "prev", "last",
                "any", "popular", "hit", "favorite", "all", "good", "new", "old", "random",
                "hindi", "bollywood", "punjabi", "desi", "english", "play", "listen",
                "another", "different", "other", "else", "change", "switch", "something",
                "latest", "trending", "top", "fresh",
            }:
                corrected = PHONETIC_SONG_CORRECTIONS.get(raw_art.lower(), raw_art)
                return ParsedIntent(
                    intent=IntentType.PLAY_ARTIST,
                    raw_text=raw_transcript,
                    query=corrected,
                )

        # 3. "play artist <artist>"
        artist_direct_match = re.match(
            r"^(?:(?:play|put\s+on|listen\s+to|start)\s+)?artist\s+(.+)$",
            normalized,
        )
        if artist_direct_match:
            artist_name = artist_direct_match.group(1).strip()
            if artist_name:
                corrected = PHONETIC_SONG_CORRECTIONS.get(artist_name.lower(), artist_name)
                return ParsedIntent(
                    intent=IntentType.PLAY_ARTIST,
                    raw_text=raw_transcript,
                    query=corrected,
                )

        # ---------------------------------------------------------------------
        # Playback: Search & Play Specific Track / Artist
        # ---------------------------------------------------------------------
        search_match = re.match(
            r"^(?:(?:play\s+(?:song\s+|track\s+|some\s+|artist\s+)?|put\s+on\s+|listen\s+to\s+|start\s+)"
            r"|(?:प्ले\s+करो|प्ले|चलाओ|चला|लगाओ|लगा|बजाओ|बजा|सुनाओ|सुना|ले)\s+(?:गाना\s+|गाने\s+|गीत\s+)?)(.+)$",
            normalized,
        )
        if not search_match:
            search_match = re.match(
                r"^(.+?)\s+(?:gaana\s+|gana\s+|song\s+|गाना\s+|गाने\s+|गीत\s+)?(?:चलाओ|चला|बजाओ|बजा|लगाओ|लगा|सुनाओ|सुना|प्ले|bajao|baja|chalao|chala|lagao|laga|sunao|suna)(?:\s+(?:दो|दे|ना|do|de))?$",
                normalized,
            )
        if search_match:
            query = search_match.group(1).strip()
            # If the remainder isn't just generic words
            if query and query not in {
                "music",
                "song",
                "audio",
                "it",
                "something",
                "anything",
                "a song",
                "some song",
                "some music",
                "the music",
                "gaana",
                "gana",
                "gaane",
                "koi",
                "kuch",
                "koi gana",
                "koi gaana",
                "kuch gana",
                "kuch gaane",
                "गाना",
                "गाने",
                "गीत",
                "कोई",
                "कुछ",
                "कोई गाना",
                "कुछ गाना",
                "next",
                "next song",
                "next track",
                "previous",
                "previous song",
                "previous track",
                "prev",
                "last song",
                "something else",
                "something different",
                "other music",
                "different music",
                "another song",
                "different song",
                "another track",
                "change song",
                "change the song",
                "switch song",
                "switch the song",
            }:
                corrected_query = PHONETIC_SONG_CORRECTIONS.get(query.lower(), query)
                return ParsedIntent(
                    intent=IntentType.SEARCH_AND_PLAY,
                    raw_text=raw_transcript,
                    query=corrected_query,
                )

        # ---------------------------------------------------------------------
        # Explicit Web Lookup ("search the web for ...", "look up ...", "google ...")
        # ---------------------------------------------------------------------
        explicit_web = re.match(
            r"^(?:search\s+(?:the\s+web|online|internet|duckduckgo|google)\s+(?:for\s+)?|look\s+up\s+|google\s+|duckduckgo\s+|tell\s+me\s+about\s+)(.+)$",
            normalized,
        )
        if explicit_web:
            wq = explicit_web.group(1).strip()
            if wq and wq not in {"a", "the", "it", "something", "anything"}:
                return ParsedIntent(intent=IntentType.WEB_SEARCH, raw_text=raw_transcript, query=wq)

        # ---------------------------------------------------------------------
        # Fallback 1: Explicit Search / Find / Get / Song / Track Commands
        # ---------------------------------------------------------------------
        explicit_search = re.match(
            r"^(?:search\s+(?:for\s+)?|find\s+(?:me\s+)?|get\s+(?:me\s+)?)(?:song\s+|track\s+|music\s+)?(.+)$",
            normalized,
        )
        if explicit_search:
            q = explicit_search.group(1).strip()
            if q and q not in {"a", "the", "something", "anything"}:
                corrected = PHONETIC_SONG_CORRECTIONS.get(q.lower(), q)
                return ParsedIntent(intent=IntentType.SEARCH_AND_PLAY, raw_text=raw_transcript, query=corrected)

        explicit_song = re.match(r"^(?:song|track)\s+(.+)$|^(?:the\s+)?(.+?)\s+(?:song|track)$", normalized)
        if explicit_song:
            q = (explicit_song.group(1) or explicit_song.group(2) or "").strip()
            if q and q not in {"a", "the", "this", "my", "play", "next", "previous"}:
                corrected = PHONETIC_SONG_CORRECTIONS.get(q.lower(), q)
                return ParsedIntent(intent=IntentType.SEARCH_AND_PLAY, raw_text=raw_transcript, query=corrected)

        # ---------------------------------------------------------------------
        # Tier 1 Approximate CPU PhraseMatcher (before direct 1-3 word song fallback)
        # ---------------------------------------------------------------------
        approx = self._phrase_matcher.match(normalized, extra_apps=self.extra_app_names)
        if approx is not None:
            if approx.route_key in _WINDOW_ROUTE_ACTIONS:
                win_act = _WINDOW_ROUTE_ACTIONS[approx.route_key]
                return ParsedIntent(
                    intent=IntentType.WINDOW_ACTION,
                    raw_text=raw_transcript,
                    query=f"{win_act}:{approx.query or ''}",
                    value=approx.value,
                )
            mapped_intent = _ROUTE_TO_INTENT.get(approx.route_key)
            if mapped_intent is not None:
                scroll_dir = "up" if approx.route_key == "SCROLL_UP" else ("down" if approx.route_key == "SCROLL_DOWN" else approx.query)
                return ParsedIntent(
                    intent=mapped_intent,
                    raw_text=raw_transcript,
                    query=scroll_dir,
                    value=5 if approx.route_key in ("SCROLL_UP", "SCROLL_DOWN") else approx.value,
                )

        if not allow_song_fallback:
            return ParsedIntent(intent=IntentType.UNKNOWN, raw_text=raw_transcript)

        # ---------------------------------------------------------------------
        # Informational Question Fallback -> Read-Only DuckDuckGo Web Q&A
        # Runs AFTER all local controls, screen pointers, and PhraseMatcher.
        # ---------------------------------------------------------------------
        if re.match(
            r"^(?:who\s+(?:is|was|are|were|won|invented|created|wrote|discovered|founded)\b"
            r"|what\s+(?:is|are|was|were|does|did|do)\s+"
            r"|when\s+(?:is|was|did|does|will)\b"
            r"|where\s+(?:is|was|are)\s+"
            r"|why\s+(?:is|are|do|does|did)\b"
            r"|how\s+(?:tall|far|old|many|much|long|fast|big|deep|high|hot|cold|does|did)\b"
            r"|how\s+do\s+(?:i|you)\s+)",
            normalized,
        ) and len(normalized.split()) >= 3:
            return ParsedIntent(intent=IntentType.WEB_SEARCH, raw_text=raw_transcript, query=normalized)

        # Explicit song commands ('play ...', 'song ...', 'search for ...') are handled above.
        # Do NOT fall back to Spotify for random unprefixed 1-3 word phrases.
        return ParsedIntent(intent=IntentType.UNKNOWN, raw_text=raw_transcript)
