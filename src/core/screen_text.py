"""Host-neutral screen text cleanup and extractive answers."""

from __future__ import annotations

import re
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, List, Optional, Sequence

from src.core.tfidf import TfidfIndex, word_terms
from src.core.web_targets import assess_url_safety, extract_first_url

_ERROR_RE = re.compile(
    r"\b(?:error|exception|traceback|failed|failure|fatal|denied|refused|timeout|timed out|crash|invalid|unable to|could not|not found|404|500|502|503)\b",
    re.IGNORECASE,
)


@dataclass
class ScreenSnapshot:
    """Structured snapshot of the currently active desktop window."""

    app_name: str
    window_title: str
    visible_lines: List[str] = field(default_factory=list)
    key_controls: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    qr_payloads: List[str] = field(default_factory=list)
    captured_at: float = field(default_factory=time.time)
    window_id: str = ""
    links: List[str] = field(default_factory=list)


def _dedupe_lines(lines: Sequence[str], limit: Optional[int] = None) -> List[str]:
    seen: set[str] = set()
    out: List[str] = []
    for raw in lines:
        cleaned = " ".join(str(raw).split()).strip()
        if len(cleaned) < 2:
            continue
        chars = [c for c in cleaned if not c.isspace()]
        tokens = cleaned.split()
        if sum(c.isalnum() for c in chars) / len(chars) < 0.4:
            continue
        if len(tokens) > 2 and sum(len(token) == 1 for token in tokens) > len(tokens) / 2:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(cleaned)
        if limit is not None and len(out) >= limit:
            break
    return out


def _display_payload(payload: str) -> str:
    text = "".join(" " if unicodedata.category(c) in ("Cc", "Cf") else c for c in payload)
    return " ".join(text.split())[:200]


def screen_errors(lines: Sequence[str]) -> list[str]:
    return [line for line in lines if _ERROR_RE.search(line)][:6]


def first_screen_link(lines: Sequence[str]) -> str | None:
    return next((target for line in lines if (target := extract_first_url(line))), None)


def representative_lines(lines: Sequence[str]) -> list[str]:
    index = TfidfIndex(lines, word_terms)
    scores = index.similarity(" ".join(lines))
    best = sorted(range(len(scores)), key=lambda i: -scores[i])[:3]
    return [lines[i] for i in sorted(best)]


def answer_screen(
    snap: ScreenSnapshot, question: str, *, mode: str = "generic", web_search: Optional[Any] = None,
    remember_link: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    q = (question or "").strip().casefold()
    wants_qr = mode == "recognize" or bool(re.search(r"\b(?:qr|barcode)\b", q))
    wants_lookup = bool(re.search(r"\b(?:look up|lookup|search(?: for)?)\b", q))
    orientation = f"You're in {snap.app_name} ({snap.window_title})."

    if wants_qr:
        if snap.qr_payloads:
            payload = snap.qr_payloads[0]
            safety = assess_url_safety(payload).summary()
            return True, f"Scanned QR code ({_display_payload(payload)}). {safety}"
        return False, f"I couldn't find a QR code in {snap.app_name} ({snap.window_title})."

    if wants_lookup and web_search is not None:
        lookup_term = (
            snap.qr_payloads[0] if snap.qr_payloads else
            next(iter(snap.errors or snap.visible_lines), snap.window_title)
        )
        ok, answer = web_search.answer_query(lookup_term)
        if ok:
            return True, answer

    if mode == "full":
        return True, f"{orientation}\n" + ("\n".join(snap.visible_lines) or "I couldn't read any text.")

    if re.search(r"\b(?:errors?|warnings?|fail(?:ures?|ed)?|bugs?|exceptions?|wrong)\b", q):
        if snap.errors:
            return True, f"In {snap.app_name}, I see {' / '.join(snap.errors[:2])}"
        return True, f"I don't see an error message in {snap.app_name} ({snap.window_title})."

    if mode == "targeted" and re.search(r"\b(?:links?|urls?)\b", q):
        link = next(iter(snap.links), None) or first_screen_link(snap.visible_lines)
        if link:
            if remember_link:
                remember_link(link)
            return True, f"I found {_display_payload(link)}. {assess_url_safety(link).summary()}"
        return False, f"I couldn't find a visible link in {snap.app_name} ({snap.window_title})."

    if mode not in ("summary", "generic") or (mode == "generic" and not re.search(r"\bscreen\b", q)):
        q_tokens = set(word_terms(q)) - {
            "whats", "is", "on", "my", "screen", "window", "say", "says", "read", "describe", "see",
            "can", "you", "tell", "me", "about", "find", "show", "please",
        }
        scored = [(len(q_tokens & set(word_terms(line))), line) for line in snap.visible_lines]
        matches = [line for score, line in sorted(scored, key=lambda item: -item[0]) if score][:3]
        if matches:
            return True, f"On {snap.app_name}, I see {' / '.join(matches)}"
        if mode == "targeted" and not wants_lookup:
            return False, f"I couldn't find that in {snap.app_name} ({snap.window_title})."

    parts = [orientation]
    if snap.errors and mode != "summary":
        parts.append(f"I see an error. {snap.errors[0]}")
    elif snap.visible_lines:
        lines = representative_lines(snap.visible_lines)
        parts.append("Visible text includes " + " / ".join(lines))
    if snap.key_controls:
        parts.append(f"Available controls include {', '.join(snap.key_controls[:4])}.")
    return True, " ".join(parts)
