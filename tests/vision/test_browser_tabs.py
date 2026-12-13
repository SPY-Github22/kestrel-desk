"""Tests for the native Chrome accessibility tab strip and screen coordinates."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from src.vision.browser_tabs import ChromeTabFinder
from src.vision.screen_locator import ScreenLocator, WindowInfo


_FAKE_ATSPI = SimpleNamespace(
    StateType=SimpleNamespace(ACTIVE="active", SHOWING="showing", ENABLED="enabled", SELECTED="selected"),
    CoordType=SimpleNamespace(SCREEN="screen", WINDOW="window"),
)


class Node:
    def __init__(self, role, name="", *, path="", children=(), flags=(), rect=None, pid=0):
        self.role = role
        self.name = name
        self.path = path
        self.children = children
        self.flags = {"showing", "enabled", *flags}
        self.rect = rect
        self.pid = pid

    def get_child_count(self):
        return len(self.children)

    def get_child_at_index(self, index):
        return self.children[index]

    def get_role_name(self):
        return self.role

    def get_name(self):
        return self.name

    def get_process_id(self):
        return self.pid

    def get_state_set(self):
        return SimpleNamespace(contains=self.flags.__contains__)

    def get_component_iface(self):
        return self if self.rect else None

    def get_extents(self, coords):
        if coords == "screen":
            raise RuntimeError("Absolute coordinates unavailable on Wayland")
        return SimpleNamespace(**dict(zip(("x", "y", "width", "height"), self.rect)))


def window(class_name="google-chrome", caption="YouTube - Google Chrome", window_id="chrome1", active=True, pid=100):
    return WindowInfo(caption, class_name, class_name, 150, 80, 800, 600, 150, 80, 800, 600, active=active, pid=pid, internal_id=window_id)


def test_only_native_tab_strip_can_supply_tab_and_close_coordinates():
    native_close = Node("push button", "Close", rect=(78, 8, 16, 16))
    tab = Node("page tab", "YouTube", path="/youtube", rect=(0, 0, 100, 32), flags=("selected",), children=(native_close,))
    second = Node("page tab", "GitHub", path="/github", rect=(100, 0, 100, 32))
    native_strip = Node("page tab list", children=(tab, second))
    page_tab = Node("page tab", "Fake browser tab", path="/forged/page", rect=(10, 100, 100, 32))
    web_content = Node("document web", children=(Node("page tab list", children=(page_tab,)),))
    window_close = Node("push button", "Close", rect=(765, 8, 20, 16))
    frame = Node("frame", "YouTube - Google Chrome", flags=("active",), rect=(0, 0, 800, 600),
                 children=(window_close, native_strip, web_content))
    chrome = Node("application", "Google Chrome", pid=100, children=(frame,))
    desktop = Node("desktop frame", children=(chrome,))
    finder = ChromeTabFinder(MagicMock(), desktop_reader=lambda: (_FAKE_ATSPI, desktop))

    report = finder.read(window())
    assert report is not None
    assert [tab.title for tab in report.tabs] == ["YouTube", "GitHub"]
    current = report.current("YouTube - Google Chrome")
    assert current.identity == "/youtube"
    assert current.close.point == (236, 96)
    assert current.select_point == (200, 96)


def test_invalid_geometry_can_supply_names_without_a_pointer():
    close = Node("push button", "Close", rect=(520, 350, 16, 16))
    tab = Node("page tab", "YouTube", path="/youtube", rect=(0, 0, 100, 32), flags=("selected",), children=(close,))
    frame = Node("frame", "YouTube", flags=("active",), rect=(0, 0, 800, 600),
                 children=(Node("page tab list", children=(tab,)),))
    app = Node("application", "Google Chrome", pid=100, children=(frame,))
    desktop = Node("desktop frame", children=(app,))
    finder = ChromeTabFinder(MagicMock(), desktop_reader=lambda: (_FAKE_ATSPI, desktop))
    strip = finder.read(window())

    assert strip is not None
    assert strip.tabs[0].close.point is None
    assert finder.read(window(pid=999)) is None


def test_chrome_focus_requires_application_identity_and_does_not_guess_among_windows(monkeypatch):
    terminal = window("konsole", "YouTube - Google Chrome", "terminal")
    first = window(active=False)
    second = window(window_id="chrome2", active=False)
    windows = [terminal, first, second]

    def raise_window(target):
        terminal.active = False
        target.active = True
        return True

    raiser = MagicMock(side_effect=raise_window)
    locator = ScreenLocator(window_lister=lambda: windows, window_raiser=raiser)
    monkeypatch.setattr("src.vision.screen_locator.time.sleep", lambda _: None)
    assert locator.chrome_window(raise_if_unique=True) is None
    raiser.assert_not_called()
    assert locator.chrome_window(resume_from_terminal="chrome2") == second
    raiser.assert_called_once_with(second)
    assert locator.chrome_window(resume_from_terminal="chrome1") == second


def test_legacy_tab_close_lookup_never_calls_window_geometry():
    locator = ScreenLocator(window_lister=lambda: [window()])
    locator.compute_target_point = MagicMock()
    result = locator.locate("where can i close my current chrome tab")

    assert not result.found
    assert result.action == "close_tab"
    locator.compute_target_point.assert_not_called()
