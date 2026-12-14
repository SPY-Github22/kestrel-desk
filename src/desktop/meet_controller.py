"""Google Meet controls scoped to the active Chrome document."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlsplit

from src.desktop.desktop_controller import DesktopController
from src.vision.browser_tabs import ChromePage, PageControl
from src.vision.screen_locator import ScreenLocator, WindowInfo

_MEETING_CODE = re.compile(r"[a-z]{3}-[a-z]{4}-[a-z]{3}", re.ASCII)
_ENTRY_LABELS = ("Enter a code or link", "Enter a meeting code", "Enter code")
_ENTRY_ROLES = ("entry", "text", "text entry", "editable text")
_BUTTON_ROLES = ("button", "push button", "toggle button")
_JOIN_LABELS = ("Join now", "Ask to join")


@dataclass
class MeetSequence:
    window_id: str = ""
    room: str = ""
    both_off: bool = False


def _meet_room(url: str) -> str | None:
    """Return the code, or an empty string for the Meet landing page."""
    try:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.netloc.casefold() != "meet.google.com":
            return None
    except ValueError:
        return None
    path = parsed.path.strip("/").lower()
    return path if not path or _MEETING_CODE.fullmatch(path) else None


class MeetController:
    def __init__(
        self, locator: ScreenLocator, desktop: DesktopController, *, is_locked: Callable[[], bool],
        paste_text: Callable[[str, Callable[[], bool]], bool],
    ) -> None:
        self._locator = locator
        self._desktop = desktop
        self._is_locked = is_locked
        self._paste_text = paste_text

    def _matches(self, window: WindowInfo, page: ChromePage, target: MeetSequence) -> bool:
        return (
            not self._is_locked()
            and (not target.window_id or window.internal_id == target.window_id)
            and _meet_room(page.url) == target.room
        )

    def _current(self, target: MeetSequence) -> ChromePage | None:
        current = self._locator.active_chrome_page()
        return current[1] if current and self._matches(*current, target) else None

    def _wait(self, labels: tuple[str, ...], roles: tuple[str, ...], target: MeetSequence):
        return self._locator.wait_for_ui_target(
            labels, accept_page=lambda window, page: self._matches(window, page, target), roles=roles,
        )

    def _act(
        self, target: MeetSequence, control: PageControl, *, focus: bool = False,
        expected_media: tuple[bool, bool] | None = None,
    ) -> bool:
        page = self._current(target)
        if page is None:
            return False
        if control.control.node is not None:
            matches = [
                item for item in page.controls if item.enabled and item.role == control.role and item.label == control.label
            ]
            if len(matches) != 1:
                return False
            control = matches[0]
        if expected_media is not None and self._media_states(page) != expected_media:
            return False
        if focus:
            if control.focus():
                return True
        else:
            result = control.control.activate()
            if result is not None:
                return result
        point = control.control.point
        return bool(point and self._desktop.click_at(*point))

    def paste_code(self, sequence: MeetSequence | None = None) -> tuple[bool, str]:
        if self._is_locked():
            return False, "Unlock the screen to paste a meeting code."
        ok, clipboard = self._desktop.read_clipboard_text()
        if not ok:
            return False, "I couldn't read a meeting code from the clipboard."
        text = clipboard.strip()
        code = text.casefold() if _MEETING_CODE.fullmatch(text.casefold()) else _meet_room(text)
        if not code or any(char.isspace() or ord(char) < 32 for char in text):
            return False, "Copy a Google Meet code or meeting link first."

        target = MeetSequence(window_id=sequence.window_id if sequence else "")
        found = self._wait(_ENTRY_LABELS, _ENTRY_ROLES, target)
        if found is None:
            return False, "I couldn't find the code input on the active Google Meet page."
        window, _, control = found
        target.window_id = window.internal_id
        if not self._act(target, control, focus=True):
            return False, "I couldn't focus the Google Meet code input."
        def focused() -> bool:
            page = self._current(target)
            return bool(page and any(
                node.focused and node.enabled and node.role in _ENTRY_ROLES
                and (not node.label or node.label.casefold() in {label.casefold() for label in _ENTRY_LABELS})
                for node in page.controls
            ))

        focus_deadline = time.monotonic() + 0.45
        while not focused():
            if time.monotonic() >= focus_deadline:
                return False, "I couldn't verify where the meeting code would be pasted."
            time.sleep(0.075)
        # Use only the validated code. This keeps link parameters and other clipboard text out of the page.
        if not self._paste_text(code, focused):
            return False, "I couldn't paste the meeting code into the verified Google Meet input."
        found = self._wait(("Join",), _BUTTON_ROLES, target)
        if found is None or not self._act(target, found[2]):
            return False, "I couldn't submit the meeting code on the Google Meet page."

        lobby = MeetSequence(window.internal_id, code)
        if self._wait(_JOIN_LABELS, _BUTTON_ROLES, lobby) is None:
            return False, "The requested Google Meet lobby didn't become ready."
        if sequence is not None:
            sequence.window_id, sequence.room = lobby.window_id, lobby.room
        return True, "The Google Meet lobby is ready."

    def get_lobby(self, sequence: MeetSequence | None = None) -> MeetSequence | None:
        if self._is_locked():
            return None
        current = self._locator.active_chrome_page()
        if not current:
            return None
        window, page = current
        room = _meet_room(page.url)
        if not room:
            return None
        if sequence and sequence.window_id and (sequence.window_id, sequence.room) != (window.internal_id, room):
            return None
        return MeetSequence(window.internal_id, room, sequence.both_off if sequence else False)

    @staticmethod
    def _media_control(page: ChromePage, device: str) -> tuple[bool, PageControl] | None:
        states = {
            f"turn on {device}": False,
            f"turn off {device}": True,
        }
        matches = []
        for control in page.controls:
            label = re.sub(r"\s*\([^()]*\)\s*$", "", control.label.casefold()).strip()
            label = label.replace("on the ", "on ").replace("off the ", "off ")
            if control.role in _BUTTON_ROLES and label in states:
                matches.append((states[label], control))
        return matches[0] if len(matches) == 1 else None

    def _wait_for_media(self, lobby: MeetSequence, device: str, *, off: bool = False):
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            page = self._current(lobby)
            if page is None:
                break
            state = self._media_control(page, device)
            if state is not None and (not off or not state[0]):
                return state
            time.sleep(0.15)
        return None

    def _media_states(self, page: ChromePage) -> tuple[bool, bool] | None:
        mic = self._media_control(page, "microphone")
        camera = self._media_control(page, "camera")
        return (mic[0], camera[0]) if mic is not None and camera is not None else None

    def media_states(self, lobby: MeetSequence) -> tuple[bool, bool] | None:
        page = self._current(lobby)
        return self._media_states(page) if page is not None else None

    def turn_off(self, operation: str, sequence: MeetSequence | None = None) -> tuple[bool, str]:
        lobby = self.get_lobby(sequence)
        if lobby is None:
            return False, "Open the Google Meet lobby in the active Chrome tab first."
        lobby.both_off = False
        devices = ("microphone", "camera") if operation == "both_off" else ("camera",)
        for device in devices:
            state = self._wait_for_media(lobby, device)
            if state is None:
                return False, f"I couldn't verify the Google Meet {device} state."
            on, control = state
            if on and (
                not control.enabled or not self._act(lobby, control)
                or self._wait_for_media(lobby, device, off=True) is None
            ):
                return False, f"I couldn't confirm that the Google Meet {device} turned off."
        if sequence is not None:
            sequence.window_id, sequence.room = lobby.window_id, lobby.room
            sequence.both_off = operation == "both_off"
        return True, "The microphone and camera are off." if operation == "both_off" else "The camera is off."

    def join(self, lobby: MeetSequence, *, expected_media: tuple[bool, bool] | None = None) -> tuple[bool, str]:
        found = self._wait(_JOIN_LABELS, _BUTTON_ROLES, lobby)
        if found is None:
            return False, "I couldn't find a join control in the same Google Meet lobby."
        page = self._current(lobby)
        if page is None:
            return False, "The verified Google Meet lobby lost focus."
        expected_media = (False, False) if lobby.both_off else expected_media
        if expected_media is not None and self._media_states(page) != expected_media:
            return False, "The microphone or camera state changed. Ask me to join again."
        control = found[2]
        if not self._act(lobby, control, expected_media=expected_media):
            return False, "I couldn't recheck or activate the Google Meet join control."
        return True, "Asked to join the Google Meet." if control.label.casefold() == "ask to join" else "Activated Join now in Google Meet."
