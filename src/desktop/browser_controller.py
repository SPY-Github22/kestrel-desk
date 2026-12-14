"""Operate Chrome tabs using the compositor and native accessibility controls."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Callable

from src.core.browser_commands import BrowserTabCommand
from src.core.readback import format_readback
from src.desktop.desktop_controller import DesktopController
from src.vision.browser_tabs import BrowserTab, BrowserTabStrip, TabControl
from src.vision.screen_locator import ScreenLocator, TargetLocation, WindowInfo

_CHROME_NAMES = {"", "chrome", "google chrome", "chromium", "chromium browser", "browser", "web browser"}
_TAB_ORDER = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
    "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}
_TAB_SEARCH = "Open Chrome's tab search with Control Shift A."
_LAST_TAB = "This is the last tab. Open another tab first to keep the Chrome window open."


@dataclass(frozen=True)
class TabCloseRequest:
    window_id: str
    tab_id: str
    title: str
    require_current: bool


@dataclass(frozen=True)
class TabChoice:
    window_id: str
    tab_id: str
    title: str
    position: int


@dataclass(frozen=True)
class BrowserResult:
    ok: bool
    message: str
    location: TargetLocation | None = None
    close_request: TabCloseRequest | None = None
    choices: tuple[TabChoice, ...] = ()


def _title_key(title: str) -> str:
    title = " ".join(re.findall(r"\w+", title.casefold()))
    for phrase, canonical in (("you tube", "youtube"), ("chat g p t", "chatgpt"), ("chat gpt", "chatgpt"), ("git hub", "github")):
        title = re.sub(rf"\b{phrase}\b", canonical, title)
    return title


class BrowserTabController:
    def __init__(self, locator: ScreenLocator, desktop: DesktopController) -> None:
        self._locator = locator
        self._desktop = desktop

    def execute(self, command: BrowserTabCommand) -> BrowserResult:
        """Resolve a tab command, returning a close request for the daemon to confirm."""
        if command.browser not in _CHROME_NAMES:
            return BrowserResult(False, "Tab controls are available for Chrome and Chromium.")
        if command.action == "bulk_close":
            return BrowserResult(False, "Specify one tab to close.")
        explicit = command.browser in {"chrome", "google chrome", "chromium", "chromium browser"}
        window = self._locator.chrome_window(raise_if_unique=explicit)
        if window is None:
            return BrowserResult(False, "Focus the Chrome window you want to use.")
        strip = self._locator.read_chrome_tabs(window)
        if strip is None:
            # Chrome may need a moment to expose its tree after AT-SPI is enabled.
            time.sleep(0.15)
            strip = self._locator.read_chrome_tabs(window)
        if strip is None:
            if command.guide and command.action == "close":
                return BrowserResult(False, "I couldn't verify the tab's X. In Chrome, it is on the tab label when visible. Closing the last tab closes the window.")
            return BrowserResult(False, f"I couldn't read Chrome's tab strip. {_TAB_SEARCH}")

        current = strip.current(window.caption)
        if command.action == "list":
            titles = [tab.title[:70] or "Untitled tab" for tab in strip.tabs[:8]]
            extra = f" and {len(strip.tabs) - len(titles)} more" if len(strip.tabs) > len(titles) else ""
            return BrowserResult(True, f"Open tabs: {', '.join(titles)}{extra}.")
        if command.action == "current":
            if current is None:
                return BrowserResult(False, "I couldn't identify the current Chrome tab.")
            return BrowserResult(True, f"The current tab is {current.title[:100] or 'untitled'}.")
        if command.action == "new":
            return self._new_tab(window, strip, command.guide)

        tab, message, matches = self._target(strip, current, command.target)
        if tab is None:
            choices = tuple(
                TabChoice(window.internal_id, match.identity, match.title, strip.tabs.index(match) + 1)
                for match in matches
            )
            return BrowserResult(False, message, choices=choices)
        return self._operate_tab(command, window, strip, tab)

    def _operate_tab(
        self, command: BrowserTabCommand, window: WindowInfo, strip: BrowserTabStrip, tab: BrowserTab,
    ) -> BrowserResult:
        if command.action == "close":
            if command.guide:
                return self._locate_close(window, tab, len(strip.tabs))
            if len(strip.tabs) <= 1:
                return BrowserResult(False, _LAST_TAB)
            if tab.close is None:
                return BrowserResult(False, "I couldn't verify a Close button on that tab.")
            title = tab.title[:100] or "untitled tab"
            request = TabCloseRequest(window.internal_id, tab.identity, tab.title, command.target == "current")
            return BrowserResult(True, format_readback(f"close the Chrome tab {title}"), close_request=request)

        if command.guide:
            return self._locate(window, tab.select_point, f"Chrome tab: {tab.title}", "tab", f"Here is the {tab.title} tab.")
        current = strip.current(window.caption)
        if current is not None and current.identity == tab.identity:
            return BrowserResult(True, f"{tab.title or 'That tab'} is already active.")
        if not self._activate(window, tab.control, tab.select_point):
            return BrowserResult(False, f"I couldn't select that tab. {_TAB_SEARCH}")
        switched = self._wait_for(window, lambda state, active: bool(active and active.identity == tab.identity))
        return BrowserResult(switched, f"Switched to {tab.title or 'the tab'}." if switched else "I couldn't verify that Chrome switched tabs.")

    def choose(self, command: BrowserTabCommand, choice: TabChoice, *, from_terminal: bool = False) -> BrowserResult:
        window = self._locator.chrome_window(resume_from_terminal=choice.window_id if from_terminal else "")
        if window is None or window.internal_id != choice.window_id:
            return BrowserResult(False, "Chrome focus changed. Ask me about the tab again.")
        if command.action == "close" and not command.guide:
            ok, message = self.confirm_close(TabCloseRequest(choice.window_id, choice.tab_id, choice.title, False))
            return BrowserResult(ok, message)
        strip = self._locator.read_chrome_tabs(window)
        if strip is None:
            return BrowserResult(False, "I couldn't recheck Chrome's tabs.")
        tab = next((item for item in strip.tabs if item.identity == choice.tab_id and item.title == choice.title), None)
        if tab is None:
            return BrowserResult(False, "The selected tab changed. Ask me about it again.")
        return self._operate_tab(command, window, strip, tab)

    def confirm_close(self, request: TabCloseRequest, *, from_terminal: bool = False) -> tuple[bool, str]:
        """Recheck the identified tab and the last-tab guard at confirmation time."""
        window = self._locator.chrome_window(resume_from_terminal=request.window_id if from_terminal else "")
        if window is None or window.internal_id != request.window_id:
            return False, "Chrome focus changed. Ask me to close the tab again."
        strip = self._locator.read_chrome_tabs(window)
        if strip is None:
            return False, "I couldn't recheck Chrome's tabs. Ask me to close the tab again."
        tab = next((tab for tab in strip.tabs if tab.identity == request.tab_id), None)
        current = strip.current(window.caption)
        if tab is None or tab.title != request.title or (request.require_current and (current is None or current.identity != request.tab_id)):
            return False, "The tab changed before confirmation. Ask me to close the tab again."
        if len(strip.tabs) <= 1:
            return False, _LAST_TAB
        # For a tab close, invoke only its own native close control.
        if tab.close is None or not self._activate(window, tab.close):
            return False, "I couldn't activate the tab's own Close button."
        closed = self._wait_for(window, lambda state, active: all(tab.identity != request.tab_id for tab in state.tabs))
        return closed, "Closed the Chrome tab." if closed else "I couldn't verify that Chrome closed the tab."

    @staticmethod
    def _target(
        strip: BrowserTabStrip, current: BrowserTab | None, selector: str,
    ) -> tuple[BrowserTab | None, str, list[BrowserTab]]:
        tabs = strip.tabs
        if selector == "current":
            return current, "I couldn't identify the current Chrome tab.", []
        if selector in {"next", "previous", "prior", "before that"}:
            if current is None:
                return None, "I couldn't identify the current Chrome tab.", []
            if selector == "before that" and current.identity == tabs[0].identity:
                return None, "The current Chrome tab is already the first tab.", []
            offset = 1 if selector == "next" else -1
            return tabs[(tabs.index(current) + offset) % len(tabs)], "", []
        if selector == "last":
            return tabs[-1], "", []
        reference = selector.removeprefix("number ")
        ordinal = re.fullmatch(r"([0-9]{1,3})(?:st|nd|rd|th)?", reference)
        number = _TAB_ORDER.get(reference)
        if ordinal or number is not None:
            if ordinal:
                number = int(ordinal.group(1))
            if 1 <= number <= len(tabs):
                return tabs[number - 1], "", []
            return None, f"Chrome has {len(tabs)} open tabs in this window.", []

        query = _title_key(selector)
        matches = [tab for tab in tabs if query and _title_key(tab.title) == query]
        if not matches:
            matches = [tab for tab in tabs if query and f" {query} " in f" {_title_key(tab.title)} "]
        if len(matches) > 1:
            return None, "More than one tab matches. Say more of the title or use its tab number.", matches
        if not matches:
            return None, f"I couldn't find that tab in this Chrome window. {_TAB_SEARCH}", []
        return matches[0], "", []

    def _new_tab(self, window: WindowInfo, strip: BrowserTabStrip, guide: bool) -> BrowserResult:
        button = strip.new_button
        if button is None:
            return BrowserResult(False, "I couldn't verify the New Tab button. In Chrome, Control T opens a tab.")
        if guide:
            return self._locate(window, button.point, "Chrome: New tab button", "new_tab", "Here is Chrome's New Tab button.")
        known = {tab.identity for tab in strip.tabs}
        if not self._activate(window, button, button.point):
            return BrowserResult(False, "I couldn't open a tab. In Chrome, Control T opens a tab.")
        opened = self._wait_for(window, lambda state, active: bool(active and active.identity not in known))
        return BrowserResult(opened, "Opened a new Chrome tab." if opened else "I couldn't verify that Chrome opened a new tab.")

    @staticmethod
    def _locate_close(window: WindowInfo, tab: BrowserTab, tab_count: int) -> BrowserResult:
        if tab_count <= 1:
            return BrowserResult(False, _LAST_TAB)
        point = tab.close.point if tab.close else None
        if point is None:
            if tab.control.point is None:
                return BrowserResult(False, "I couldn't verify the tab's X. In Chrome, look for it on the tab label when visible.")
            return BrowserTabController._locate(
                window, tab.control.point, f"Chrome tab: {tab.title}", "tab",
                "Here is the tab itself. Its X appears on the tab label when visible.",
            )
        return BrowserTabController._locate(
            window, point, f"Chrome: Close tab {tab.title}", "close_tab",
            "Here is the close button on that Chrome tab.",
        )

    @staticmethod
    def _locate(window: WindowInfo, point: tuple[int, int] | None, label: str, action: str, message: str) -> BrowserResult:
        if point is None:
            return BrowserResult(False, "I couldn't verify where that tab control is on screen.")
        return BrowserResult(True, message, location=TargetLocation(*point, label, "Chrome", action, window=window, speech=message))

    def _activate(self, window: WindowInfo, control: TabControl, point: tuple[int, int] | None = None) -> bool:
        active = self._locator.chrome_window()
        if active is None or active.internal_id != window.internal_id:
            return False
        result = control.activate()
        if result is not None:
            return result
        if point is None or (active.x, active.y, active.width, active.height) != (window.x, window.y, window.width, window.height):
            return False
        return self._desktop.click_on_primary_screen(*point)

    def _wait_for(self, window: WindowInfo, changed: Callable[[BrowserTabStrip, BrowserTab | None], bool]) -> bool:
        for _ in range(4):
            time.sleep(0.12)
            active = self._locator.chrome_window()
            if active is None or active.internal_id != window.internal_id:
                return False
            strip = self._locator.read_chrome_tabs(active)
            if strip is not None and changed(strip, strip.current(active.caption)):
                return True
        return False
