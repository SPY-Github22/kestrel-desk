"""Read Chrome's native tab strip through AT-SPI, excluding page content."""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Iterator

from src.vision.atspi_locator import AtspiTargetFinder

if TYPE_CHECKING:
    from src.vision.screen_locator import WindowInfo

logger = logging.getLogger(__name__)
CHROME_CLASSES = frozenset({"google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "com.google.chrome"})
_CHROME_APPS = CHROME_CLASSES | {"chrome", "google chrome", "chromium browser"}
_BUTTONS = {"button", "push button", "toggle button"}
_CLOSE_LABELS = {"close", "close tab", "close this tab", "close tab button"}
_IGNORED_ROLES = {"embedded", "dialog", "alert", "menu", "popup menu", "tool tip"}


@dataclass(frozen=True)
class FrameGeometry:
    coordinate_type: Any
    dx: int
    dy: int
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class TabControl:
    node: Any
    box: tuple[int, int, int, int] | None

    @property
    def point(self) -> tuple[int, int] | None:
        if self.box is None:
            return None
        x, y, width, height = self.box
        return x + width // 2, y + height // 2

    def activate(self) -> bool | None:
        """Invoke a native control action if its accessibility interface exposes one."""
        try:
            action = self.node.get_action_iface()
            if action is not None:
                for index in range(action.get_n_actions()):
                    if (action.get_action_name(index) or "").casefold() in {"click", "press", "activate", "default", "select"}:
                        return bool(action.do_action(index))
        except Exception as exc:
            logger.debug("Browser accessibility action failed: %s", type(exc).__name__)
            return False
        return None


@dataclass(frozen=True)
class PageControl:
    label: str
    role: str
    control: TabControl
    enabled: bool
    focused: bool = False

    def focus(self) -> bool:
        try:
            component = self.control.node.get_component_iface()
            return bool(component and component.grab_focus())
        except Exception:
            return False


@dataclass(frozen=True)
class ChromePage:
    url: str
    controls: tuple[PageControl, ...]


@dataclass(frozen=True)
class BrowserTab:
    identity: str
    title: str
    selected: bool
    control: TabControl
    close: TabControl | None = None
    buttons: tuple[TabControl, ...] = ()

    @property
    def select_point(self) -> tuple[int, int] | None:
        """Choose a point on the tab itself, clear of its close and other buttons."""
        if self.control.box is None:
            return None
        x, y, width, height = self.control.box
        if width < 18 or height < 12 or any(button.box is None for button in self.buttons):
            return None
        for fraction in (0.5, 0.25, 0.75):
            px, py = x + int(width * fraction), y + height // 2
            if all(not _contains(button.box, px, py, margin=3) for button in self.buttons):
                return px, py
        return None


@dataclass(frozen=True)
class BrowserTabStrip:
    tabs: tuple[BrowserTab, ...]
    new_button: TabControl | None = None

    def current(self, caption: str) -> BrowserTab | None:
        selected = [tab for tab in self.tabs if tab.selected]
        if len(selected) == 1:
            return selected[0]
        # Chromium can expose multiple selected tabs. Match the window caption exactly
        # against those tabs to distinguish the current one when possible.
        title = _without_browser_suffix(caption)
        matching = [tab for tab in (selected or self.tabs) if _without_browser_suffix(tab.title) == title]
        return matching[0] if title and len(matching) == 1 else None


def is_chrome_window(window: WindowInfo) -> bool:
    return bool({window.resource_class.casefold(), window.resource_name.casefold()} & CHROME_CLASSES)


def _without_browser_suffix(title: str) -> str:
    return re.sub(
        r"\s+[-–—]\s+(?:Google Chrome|Chromium)(?:\s+.*)?$", "", title, flags=re.I,
    ).strip().casefold()


def _contains(box: tuple[int, int, int, int] | None, x: int, y: int, margin: int = 0) -> bool:
    if box is None:
        return False
    bx, by, width, height = box
    return bx - margin <= x < bx + width + margin and by - margin <= y < by + height + margin


def _children(node: Any) -> Iterator[Any]:
    count = node.get_child_count()
    if count > 600:
        raise TimeoutError("Chrome accessibility subtree exceeded its node limit")
    for index in range(count):
        child = node.get_child_at_index(index)
        if child is not None:
            yield child


def _role(node: Any) -> str:
    return (node.get_role_name() or "").casefold()


def _read_desktop() -> tuple[Any, Any]:
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi

    return Atspi, Atspi.get_desktop(0)


class ChromeTabFinder:
    """Bind the compositor's Chrome window to its native accessibility tab strip."""

    def __init__(
        self,
        accessibility: AtspiTargetFinder,
        desktop_reader: Callable[[], tuple[Any, Any]] = _read_desktop,
    ) -> None:
        self._accessibility = accessibility
        self._desktop_reader = desktop_reader

    def read(self, window: WindowInfo) -> BrowserTabStrip | None:
        self._accessibility.ensure_a11y_enabled()
        try:
            atspi, desktop = self._desktop_reader()
            deadline = time.monotonic() + 0.6
            frame = self._find_frame(window, desktop, atspi, deadline)
            if frame is None:
                return None

            regions = self._walk(frame, {"page tab list"}, deadline)
            shown_regions = [node for node in regions if self._state(node, atspi.StateType.SHOWING)]
            if len(shown_regions) != 1:
                return None

            geometry = self._frame_geometry(frame, window, atspi)
            tabs = []
            new_controls = []
            for node in self._walk(shown_regions[0], {"page tab", *_BUTTONS}, deadline):
                if _role(node) == "page tab":
                    tab = self._read_tab(node, geometry, atspi, deadline)
                    if tab is not None:
                        tabs.append(tab)
                elif (node.get_name() or "").casefold() in {"new tab", "open new tab"} and self._available(node, atspi):
                    new_controls.append(TabControl(node, self._box(node, geometry)))
            if time.monotonic() > deadline or not tabs or len({tab.identity for tab in tabs}) != len(tabs):
                return None
            new_button = new_controls[0] if len(new_controls) == 1 else None
            return BrowserTabStrip(tuple(tabs), new_button)
        except Exception as exc:
            logger.debug("Could not read native Chrome tabs: %s", type(exc).__name__)
            return None

    def _find_frame(self, window: WindowInfo, desktop: Any, atspi: Any, deadline: float) -> Any | None:
        frames = []
        for app in _children(desktop):
            if time.monotonic() > deadline:
                return None
            pid = app.get_process_id()
            name = (app.get_name() or "").casefold()
            if window.pid and pid:
                if window.pid != pid:
                    continue
            elif name not in _CHROME_APPS:
                continue
            frames.extend(node for node in _children(app) if _role(node) == "frame")
        return self._select_frame(frames, window, atspi)

    def read_page(self, window: WindowInfo, *, deadline: float) -> ChromePage | None:
        """Read the visible top-level document and its controls from the verified Chrome frame."""
        self._accessibility.ensure_a11y_enabled()
        try:
            atspi, desktop = self._desktop_reader()
            frame = self._find_frame(window, desktop, atspi, deadline)
            if frame is None:
                return None
            documents = [
                node for node in self._walk(frame, {"document web", "document frame"}, deadline)
                if self._state(node, atspi.StateType.SHOWING)
            ]
            if len(documents) != 1:
                return None
            document = documents[0]
            iface = document.get_document_iface()
            url = iface.get_document_attribute_value("URI") if iface else None
            if not url:
                return None
            geometry = self._frame_geometry(frame, window, atspi)
            roles = {*_BUTTONS, "entry", "text", "text entry", "editable text"}
            controls = tuple(
                PageControl(
                    " ".join((node.get_name() or node.get_description() or "").split()),
                    _role(node), TabControl(node, self._box(node, geometry)),
                    self._state(node, atspi.StateType.ENABLED),
                    self._state(node, atspi.StateType.FOCUSED),
                )
                for node in self._walk(document, roles, deadline)
                if self._state(node, atspi.StateType.SHOWING)
            )
            return ChromePage(url, controls)
        except Exception as exc:
            logger.debug("Could not read Chrome page controls: %s", type(exc).__name__)
            return None

    @staticmethod
    def _state(node: Any, state_type: Any) -> bool:
        states = node.get_state_set()
        return bool(states and states.contains(state_type))

    @classmethod
    def _available(cls, node: Any, atspi: Any) -> bool:
        return cls._state(node, atspi.StateType.SHOWING) and cls._state(node, atspi.StateType.ENABLED)

    @classmethod
    def _select_frame(cls, frames: list[Any], window: WindowInfo, atspi: Any) -> Any | None:
        active = [frame for frame in frames if cls._state(frame, atspi.StateType.ACTIVE)]
        if len(active) == 1:
            return active[0]
        title = _without_browser_suffix(window.caption)
        matching = [frame for frame in (active or frames) if _without_browser_suffix(frame.get_name() or "") == title]
        return matching[0] if title and len(matching) == 1 else None

    @staticmethod
    def _walk(root: Any, wanted: set[str], deadline: float) -> Iterator[Any]:
        stack = list(reversed(list(_children(root))))
        for _ in range(600):
            if not stack:
                return
            if time.monotonic() > deadline:
                raise TimeoutError("Chrome accessibility traversal timed out")
            node = stack.pop()
            role = _role(node)
            if role in wanted:
                yield node
            elif not role.startswith("document") and role not in _IGNORED_ROLES:
                stack.extend(reversed(list(_children(node))))
        raise TimeoutError("Chrome accessibility traversal exceeded its node limit")

    def _read_tab(
        self, node: Any, geometry: FrameGeometry | None, atspi: Any, deadline: float,
    ) -> BrowserTab | None:
        identity = getattr(node, "path", "")
        if not identity:
            return None
        title = " ".join((node.get_name() or "").split())
        available = self._available(node, atspi)
        tab_box = self._box(node, geometry) if available else None
        buttons = []
        close_buttons = []
        if available:
            for button in self._walk(node, _BUTTONS, deadline):
                if not self._available(button, atspi):
                    continue
                control = TabControl(button, self._box(button, geometry))
                buttons.append(control)
                if (button.get_name() or "").strip().casefold() in _CLOSE_LABELS:
                    if control.point is not None and not _contains(tab_box, *control.point):
                        control = TabControl(button, None)
                    close_buttons.append(control)
        return BrowserTab(
            identity, title, self._state(node, atspi.StateType.SELECTED),
            TabControl(node if available else None, tab_box),
            close_buttons[0] if len(close_buttons) == 1 else None, tuple(buttons),
        )

    @staticmethod
    def _frame_geometry(frame: Any, window: WindowInfo, atspi: Any) -> FrameGeometry | None:
        component = frame.get_component_iface()
        if component is None:
            return None
        cx, cy = round(window.client_x), round(window.client_y)
        cw, ch = round(window.client_width), round(window.client_height)
        try:
            bounds = component.get_extents(atspi.CoordType.SCREEN)
            if abs(bounds.x - cx) <= 2 and abs(bounds.y - cy) <= 2 and abs(bounds.width - cw) <= 4 and abs(bounds.height - ch) <= 4:
                return FrameGeometry(atspi.CoordType.SCREEN, 0, 0, cx, cy, cw, ch)
        except Exception:
            pass
        try:
            bounds = component.get_extents(atspi.CoordType.WINDOW)
            if abs(bounds.width - cw) <= 4 and abs(bounds.height - ch) <= 4:
                return FrameGeometry(atspi.CoordType.WINDOW, cx - bounds.x, cy - bounds.y, cx, cy, cw, ch)
        except Exception:
            pass
        return None

    @staticmethod
    def _box(node: Any, geometry: FrameGeometry | None) -> tuple[int, int, int, int] | None:
        if geometry is None:
            return None
        try:
            component = node.get_component_iface()
            if component is None:
                return None
            rect = component.get_extents(geometry.coordinate_type)
        except Exception:
            return None
        x, y = rect.x + geometry.dx, rect.y + geometry.dy
        width, height = rect.width, rect.height
        if width < 4 or height < 4 or not (
            geometry.x <= x and geometry.y <= y
            and x + width <= geometry.x + geometry.width and y + height <= geometry.y + geometry.height
        ):
            return None
        return x, y, width, height
