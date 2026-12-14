"""Deterministic, extractive Markdown formatting for live discussion notes."""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass
from datetime import datetime

_START = re.compile(
    r"(?:start taking (?:live )?notes|(?:start|take|record|begin) (?:live )?(?:meeting |discussion )?notes"
    r"(?: (?:of|for) (?:this|the|our) (?:discussion|meeting))?|listen to (?:our|this|the) discussion and take notes)",
    re.I,
)
_STOP = re.compile(r"(?:stop taking notes|(?:stop|end|finish) (?:live )?(?:discussion |meeting )?notes|save and close notes)", re.I)
_ALEXA = re.compile(r"^(?:(?:hey|ok(?:ay)?)\s+)?alexa[\s,.:!–—-]+", re.I)
_TOPIC = re.compile(r"^(?:let'?s talk about|moving on to|next topic(?: is)?|regarding|topic(?: is)?)\s+(.+)", re.I)
_DECISION = re.compile(r"\b(?:we decided|decided to|let'?s go with|agreed on|we agree|finali[sz]ed|approved|confirmed)\b", re.I)
_ACTION = re.compile(r"\b(?:we need to|i will|i'll|we should|let'?s|make sure to|to\s?do|action item|assigned to|follow up on)\b", re.I)
_QUESTION = re.compile(r"^(?:why|how do we|should we|what if|can we|who will|what should)\b", re.I)
_DETAIL = re.compile(r"^(?:because|for example|such as|specifically|meaning|which means|in particular)\b", re.I)
_FILLER = re.compile(r"(?<![\w'])\b(?:um+|uh+|er+|you know|i mean)\b[ ,]*", re.I)
_LEADING_FILLER = re.compile(r"^(?:(?:basically|literally|so|well)\s*[,–—]\s*|(?:um+|uh+|er+)\s+)+", re.I)
_REPEAT = re.compile(r"\b(\w+)(?:\s+\1\b)+", re.I)
_CLAUSE = re.compile(r"[;!?](?=\s|$)|(?<!\b[A-Z])\.(?=\s|$)|,\s+(?=(?:and then|also|however|next)\b)")
_URL = re.compile(r"https?://[^\s]+", re.I)
_NEGATION = {"no", "not", "never", "without", "cannot", "don", "won", "isn", "shouldn"}


def note_command(text: str) -> str | None:
    """Recognize complete note commands. Ordinary discussion remains text."""
    phrase = _ALEXA.sub("", text.strip()).strip(" .!?")
    phrase = re.sub(r"^please\s+|\s+please$", "", " ".join(phrase.split()), flags=re.I)
    if _STOP.fullmatch(phrase):
        return "stop"
    if _START.fullmatch(phrase):
        return "start"
    return None


def split_note_stop(text: str) -> tuple[str, bool]:
    """Allow a stop directive on its own or after discussion with an explicit wake word."""
    if note_command(text) == "stop":
        return "", True
    for match in re.finditer(r"\balexa[\s,.:!–—-]+", text, re.I):
        # Require a sentence boundary for an inline directive to avoid quoted discussion.
        prefix = text[:match.start()].rstrip()
        if prefix.endswith((".", "!", "?", ";")) and note_command(text[match.start():]) == "stop":
            return prefix, True
    return text, False


def clean_transcript(text: str) -> str:
    text = " ".join(text.replace("’", "'").split())
    text = _LEADING_FILLER.sub("", text)
    text = _FILLER.sub("", text)
    return _REPEAT.sub(r"\1", text).strip(" ,")


def _clauses(text: str):
    # Never treat punctuation inside a URL or an abbreviation such as e.g. as a boundary.
    protected = [(match.start(), match.start() + len(match.group().rstrip(".,;!?"))) for match in _URL.finditer(text)]
    protected.extend(match.span() for match in re.finditer(r"\b(?:e\.g\.|i\.e\.|(?:[A-Z]\.){2,})", text))
    start = 0
    for match in _CLAUSE.finditer(text):
        if any(left <= match.start() < right for left, right in protected):
            continue
        end = match.start() if match.group().startswith(",") else match.end()
        yield text[start:end]
        start = match.end()
    yield text[start:]


def _capitalize(text: str) -> str:
    return text[:1].upper() + text[1:]


@dataclass
class NoteStats:
    pointers: int = 0
    actions: int = 0
    decisions: int = 0
    questions: int = 0
    topics: int = 0


class DiscussionNoteFormatter:
    def __init__(self) -> None:
        self.stats = NoteStats()
        self._recent: deque[frozenset[str]] = deque(maxlen=12)
        self._has_parent = False

    def format_chunk(self, raw_text: str) -> list[str]:
        lines = []
        for clause in _clauses(raw_text):
            text = clean_transcript(clause)
            text = re.sub(r"^(?:and then|also|however|next)\s+(?!topic\b)", "", text, flags=re.I)
            text = re.sub(r"[,;]?\s+\b(?:and|or|but)\s*[.;]?$", "", text, flags=re.I)
            text = text.strip(" ,;")
            tokens = frozenset(re.findall(r"[^\W_]+", text.casefold()))
            if not tokens:
                continue
            sensitive = {token for token in tokens if token in _NEGATION or token.isdecimal()}
            if any(
                len(tokens & old) / len(tokens | old) >= 0.82
                and sensitive == {token for token in old if token in _NEGATION or token.isdecimal()}
                for old in self._recent
            ):
                continue
            self._recent.append(tokens)
            topic = _TOPIC.fullmatch(text)
            if topic:
                title = topic.group(1).rstrip(" .!?;")
                if title:
                    lines.extend(("", f"## {title.title()}"))
                    self.stats.topics += 1
                    self._has_parent = False
                continue
            # A question containing "we should" stays a question. A specific decision
            # such as "let's go with" takes precedence over a generic action cue.
            self.stats.pointers += 1
            if text.endswith("?") or _QUESTION.search(text):
                lines.append(f"- **Question:** {_capitalize(text)}")
                self.stats.questions += 1
            elif _DECISION.search(text):
                lines.append(f"- **Decision:** {_capitalize(text)}")
                self.stats.decisions += 1
            elif _ACTION.search(text):
                lines.append(f"- [ ] **Action:** {_capitalize(text)}")
                self.stats.actions += 1
            elif self._has_parent and _DETAIL.search(text):
                lines.append(f"  - {_capitalize(text)}")
            else:
                lines.append(f"- {_capitalize(text)}")
            self._has_parent = True
        return lines


def format_header(started_at: datetime, title: str = "Discussion Notes") -> str:
    return f"# {' '.join(title.split())} — {started_at:%Y-%m-%d %H:%M}\n\n"


def format_footer(elapsed_sec: float, stats: NoteStats) -> str:
    minutes, seconds = divmod(max(0, int(elapsed_sec)), 60)
    return (
        f"\n---\n**Summary:** {stats.pointers} pointers ({stats.actions} action items, "
        f"{stats.decisions} decisions, {stats.questions} questions) • Duration: {minutes:02d}m {seconds:02d}s\n"
    )
