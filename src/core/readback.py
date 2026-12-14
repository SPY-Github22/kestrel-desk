"""Wording and reply matching for bound confirmations and choices."""

from __future__ import annotations

import re
from collections.abc import Sequence


def format_readback(action_phrase: str, reason: str = "") -> str:
    question = f"So you want me to {action_phrase.strip().rstrip('?.!')}?"
    return f"{question} {reason.strip()}" if reason.strip() else question


_ORDINALS = (
    "first", "second", "third", "fourth", "fifth",
    "sixth", "seventh", "eighth", "ninth", "tenth",
)
_NUMBERS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve")


def choice_key(text: str) -> str:
    text = re.sub(r"[^\w ]", " ", text.casefold())
    text = re.sub(r"\b([ap])\s+m\b", r"\1m", text)
    for number, word in enumerate(_NUMBERS):
        text = re.sub(rf"\b{word}\s+(?=(?:am|pm)\b)", f"{number} ", text)
    text = re.sub(r"\b([0-9]{1,2})\s+00\s+(am|pm)\b", r"\1 \2", text)
    text = re.sub(r"\b0([1-9])(?=\s+(?:[0-9]{2}\s+)?(?:am|pm)\b)", r"\1", text)
    text = re.sub(r"^\s*(?:the|my)\s+", "", text)
    text = re.sub(r"\s+one\s*$", "", text)
    return " ".join(text.split())


def choice_index(reply: str, aliases: Sequence[Sequence[str]]) -> int | None:
    """Accept an ordinal or a unique name from the offered choices."""
    key = choice_key(reply)
    reference = key.removeprefix("option ").removeprefix("number ")
    number = re.fullmatch(r"([0-9]{1,3})(?:st|nd|rd|th)?", reference)
    index = None
    if number:
        index = int(number[1]) - 1
    elif reference in _ORDINALS:
        index = _ORDINALS.index(reference)
    elif reference in _NUMBERS[1:]:
        index = _NUMBERS.index(reference) - 1
    elif reference == "last":
        index = len(aliases) - 1
    if index is not None and 0 <= index < len(aliases):
        return index
    matches = [i for i, group in enumerate(aliases) if key and key in {choice_key(alias) for alias in group}]
    return matches[0] if len(matches) == 1 else None


def looks_like_choice(reply: str, aliases: Sequence[Sequence[str]]) -> bool:
    key = choice_key(reply)
    return bool(
        re.fullmatch(
            r"(?:(?:option|number|reminder|tab|window) )?[0-9]{1,3}(?:st|nd|rd|th)?"
            r"|[0-9]{1,2}(?: [0-9]{2})? (?:am|pm)(?: reminder)?", key,
        )
        or key in (*_ORDINALS, *_NUMBERS, "last")
        or any(key == choice_key(alias) for group in aliases for alias in group)
    )


def format_choices(question: str, labels: Sequence[str]) -> str:
    if len(labels) == 2:
        first, second = labels
        if first.endswith(" reminder") and second.endswith(" reminder"):
            second = second.removesuffix(" reminder") + " one"
        return f"{question} The {first} or the {second}?"
    choices = " ".join(f"Option {i}. {label}." for i, label in enumerate(labels, 1))
    return f"{question} {choices}"
