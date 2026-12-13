"""Recognize browser tab commands before desktop window and media rules."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class BrowserTabCommand:
    action: str
    target: str = "current"
    browser: str = ""
    guide: bool = False


_BROWSER = r"(?:(?:google\s+)?chrome(?:\s+browser)?|chromium(?:\s+browser)?|firefox|brave|(?:microsoft\s+)?edge|vivaldi|opera|(?:web\s+)?browser)"
_GUIDANCE = re.compile(
    r"^(?:(?:show|tell)\s+me\s+)?(?:where|how)\s+"
    r"(?:(?:can\s+i|do\s+i|should\s+i|could\s+i|to|is|are)\s+)?"
    r"(?:(?:click|press|tap)\s+(?:to\s+)?)?"
    r"|^(?:show\s+me|(?:point\s+(?:to|at|out))|highlight|locate|find)\s+"
)
_POSITION = (
    r"(?:[0-9]{1,3}(?:st|nd|rd|th)?|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth"
    r"|one|two|three|four|five|six|seven|eight|nine|ten|last)"
)
_CURRENT = {"", "it", "this", "that", "current", "active", "selected", "open", "i m on", "i am on", "is active"}
_SWITCH = r"(?:switch|change|move|jump|go|select|focus|activate)"
_ARTICLES = r"(?:(?:my|the|a|this|that|an|only|just)\s+)*"


def _tab_target(text: str) -> str:
    text = re.sub(rf"^{_ARTICLES}", "", text.strip())
    text = re.sub(r"\s+(?:tab|tabs)$", "", text).strip()
    text = re.sub(r"^tab\s+", "", text).strip()
    text = re.sub(rf"^{_ARTICLES}", "", text).strip()
    return "current" if text in _CURRENT or text in {"tab", "tabs"} else text


def parse_browser_tab_command(text: str) -> BrowserTabCommand | None:
    """Return a tab operation when the utterance has an explicit browser-tab scope."""
    browser = ""
    suffix = re.search(rf"\s+(?:in|on|using|from)\s+(?:the\s+)?({_BROWSER})$", text)
    adjective = re.search(rf"\b({_BROWSER})\s+(?=(?:(?:current|active|selected)\s+)?tabs?\b)", text)
    if suffix:
        browser = suffix.group(1)
        text = text[:suffix.start()]
    elif adjective:
        browser = adjective.group(1)
        text = text[:adjective.start()] + text[adjective.end():]
    if browser in {"chrome browser", "google chrome browser"}:
        browser = "chrome"
    if not re.search(r"\btabs?\b", text):
        named_switch = re.fullmatch(r"switch\s+(?:over\s+)?to\s+(.+)", text) if suffix else None
        if named_switch:
            return BrowserTabCommand("switch", _tab_target(named_switch.group(1)), browser)
        return None

    guided = _GUIDANCE.match(text)
    body = text[guided.end():] if guided else text
    body = re.sub(rf"^{_ARTICLES}", "", body)
    explicit_click = bool(re.match(r"^(?:click|press|tap)\b", body))
    body = re.sub(r"^(?:click(?:\s+on)?|press|tap)\s+(?:to\s+)?", "", body)
    body = re.sub(rf"^{_ARTICLES}x\s+(?:on|for|of)\s+", "close ", body)

    close = re.fullmatch(r"(?:close|shut|exit|remove)\s+(.+)", body)
    if guided and close is None:
        close = re.search(r"\b(?:close|shut|exit|remove)\s+(.+\btabs?\b.*)$", body)
    post_close = re.fullmatch(r"((?:.*\s+)?tabs?)\s+(?:close|x)\s+button", body)
    if close or post_close:
        if re.search(r"\b(?:window|windows)\b", body.split("tab", 1)[0]):
            return None
        raw_target = (close or post_close).group(1)
        raw_target = re.sub(r"^(?:the\s+)?(?:x\s+)?button\s+(?:on|for|of)\s+", "", raw_target)
        if re.search(r"\btabs?\b", raw_target):
            if re.search(r"\btabs\b|\b(?:all|other|both)\b", raw_target):
                return BrowserTabCommand("bulk_close", browser=browser)
            target = re.sub(r"^(?:named|called)\s+", "", _tab_target(raw_target))
            return BrowserTabCommand("close", target, browser, bool(guided))

    if re.fullmatch(r"(?:(?:open|add|create)\s+)?(?:a\s+)?new\s+tab", body):
        return BrowserTabCommand("new", browser=browser, guide=bool(guided))
    if re.fullmatch(r"(?:(?:list|show(?:\s+me)?|what\s+are)\s+(?:(?:my|the|all|open)\s+)*tabs|what\s+tabs\s+are\s+open)", body) or (
        guided and body in {"tabs", "open tabs"}
    ):
        return BrowserTabCommand("list", browser=browser)
    if re.fullmatch(
        r"(?:(?:which|what)\s+tab\s+(?:am\s+i\s+on|is\s+(?:open|active|selected))"
        r"|what\s+is\s+(?:(?:my|the)\s+)?(?:current|active|selected)\s+tab)",
        body,
    ):
        return BrowserTabCommand("current", browser=browser)

    switch = re.fullmatch(
        rf"(?:{_SWITCH})\s+{_ARTICLES}tab\s+to\s+(.+)"
        rf"|(?:{_SWITCH})\s+(?:to\s+)?(.+\btab\b.*|tab\b.*)"
        rf"|((?:next|previous|prior|last|{_POSITION})\s+tab|tab\s+{_POSITION})",
        body,
    )
    if switch:
        target = next(group for group in switch.groups() if group is not None)
        return BrowserTabCommand("switch", _tab_target(target), browser, bool(guided))

    if (guided or (explicit_click and browser)) and re.fullmatch(rf"(?:{_ARTICLES}.+\s+tab|tab\s+{_POSITION})", body):
        return BrowserTabCommand("switch", _tab_target(body), browser, bool(guided))
    return None
