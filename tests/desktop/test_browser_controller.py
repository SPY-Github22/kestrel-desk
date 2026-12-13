"""Tests for browser actions, confirmation, and focus/target revalidation."""

from unittest.mock import MagicMock

from src.core.browser_commands import BrowserTabCommand
from src.desktop.browser_controller import BrowserTabController
from src.vision.browser_tabs import BrowserTab, BrowserTabStrip, TabControl
from src.vision.screen_locator import WindowInfo


def _tab(title, identity, selected=False):
    node = MagicMock()
    node.get_action_iface.return_value = None
    close_button = MagicMock()
    action = close_button.get_action_iface.return_value
    action.get_n_actions.return_value = 1
    action.get_action_name.return_value = "click"
    action.do_action.return_value = True
    return BrowserTab(
        identity, title, selected, TabControl(node, (100, 12, 100, 32)),
        TabControl(close_button, (178, 20, 16, 16)), (),
    )


def _controller():
    locator, desktop = MagicMock(), MagicMock()
    locator.chrome_window.return_value = WindowInfo(
        "YouTube - Google Chrome", "google-chrome", "google-chrome",
        0, 0, 800, 600, 0, 0, 800, 600, active=True, internal_id="chrome1",
    )
    return BrowserTabController(locator, desktop), locator, desktop


def test_switch_to_existing_youtube_tab_by_title_and_verify_selection(monkeypatch):
    monkeypatch.setattr("src.desktop.browser_controller.time.sleep", lambda _: None)
    browser, locator, desktop = _controller()
    original = BrowserTabStrip((_tab("GitHub", "/github", True), _tab("A Video - YouTube", "/youtube")))
    switched = BrowserTabStrip((_tab("GitHub", "/github"), _tab("A Video - YouTube", "/youtube", True)))
    locator.read_chrome_tabs.side_effect = [original, switched]
    command = BrowserTabCommand("switch", "you tube", "chrome")

    assert browser.execute(command).ok
    desktop.click_on_primary_screen.assert_called_once_with(150, 28)


def test_ambiguous_or_missing_title_leaves_ui_untouched():
    browser, locator, desktop = _controller()
    locator.read_chrome_tabs.return_value = BrowserTabStrip((
        _tab("First video - YouTube", "/video1", True),
        _tab("Second video - YouTube", "/video2"),
    ))
    assert "More than one" in browser.execute(BrowserTabCommand("switch", "youtube")).message
    assert "couldn't find" in browser.execute(BrowserTabCommand("switch", "GitHub")).message
    desktop.click_on_primary_screen.assert_not_called()


def test_guidance_targets_the_tabs_actual_close_control_and_does_not_click():
    browser, locator, desktop = _controller()
    current = _tab("YouTube", "/youtube", True)
    locator.read_chrome_tabs.return_value = BrowserTabStrip((current, _tab("GitHub", "/github")))
    result = browser.execute(BrowserTabCommand("close", "current", "chrome", guide=True))

    assert result.ok
    assert (result.location.x, result.location.y) == current.close.point
    assert result.location.action == "close_tab"
    desktop.click_on_primary_screen.assert_not_called()
    current.close.node.get_action_iface.assert_not_called()

    locator.read_chrome_tabs.return_value = BrowserTabStrip((current,))
    result = browser.execute(BrowserTabCommand("close", "current", "chrome", guide=True))
    assert result.location is None
    assert "last tab" in result.message


def test_guidance_uses_the_tab_label_when_the_native_close_button_is_hidden():
    browser, locator, desktop = _controller()
    current = BrowserTab("/youtube", "YouTube", True, TabControl(MagicMock(), (100, 12, 100, 32)))
    locator.read_chrome_tabs.return_value = BrowserTabStrip((current, _tab("GitHub", "/github")))
    result = browser.execute(BrowserTabCommand("close", guide=True))
    assert result.ok and result.location.action == "tab"
    assert (result.location.x, result.location.y) == current.control.point
    assert "tab itself" in result.message
    desktop.click_on_primary_screen.assert_not_called()


def test_confirmed_close_rechecks_active_tab_and_only_uses_original_close_button(monkeypatch):
    monkeypatch.setattr("src.desktop.browser_controller.time.sleep", lambda _: None)
    browser, locator, desktop = _controller()
    current, other = _tab("YouTube", "/youtube", True), _tab("GitHub", "/github")
    locator.read_chrome_tabs.return_value = BrowserTabStrip((current, other))
    result = browser.execute(BrowserTabCommand("close", browser="chrome"))
    request = result.close_request
    current.close.node.get_action_iface.assert_not_called()

    locator.read_chrome_tabs.return_value = BrowserTabStrip((current,))
    assert "last tab" in browser.confirm_close(request)[1]
    current.close.node.get_action_iface.assert_not_called()

    locator.read_chrome_tabs.return_value = BrowserTabStrip((_tab("YouTube", "/youtube"), _tab("GitHub", "/github", True)))
    assert "changed" in browser.confirm_close(request)[1]
    current.close.node.get_action_iface.assert_not_called()

    foreground = locator.chrome_window.return_value
    locator.chrome_window.return_value = None
    assert "focus changed" in browser.confirm_close(request)[1]
    locator.chrome_window.return_value = foreground

    locator.read_chrome_tabs.side_effect = [BrowserTabStrip((current, other)), BrowserTabStrip((other,))]
    assert browser.confirm_close(request, from_terminal=True) == (True, "Closed the Chrome tab.")
    locator.chrome_window.assert_any_call(resume_from_terminal="chrome1")
    current.close.node.get_action_iface.return_value.do_action.assert_called_once_with(0)
    other.close.node.get_action_iface.assert_not_called()
    desktop.click_on_primary_screen.assert_not_called()


def test_current_named_and_numbered_tabs_share_the_same_scope():
    browser, locator, _ = _controller()
    current = _tab("YouTube", "/youtube", True)
    locator.read_chrome_tabs.return_value = BrowserTabStrip((current, _tab("GitHub", "/github")))
    assert browser.execute(BrowserTabCommand("current")).message == "The current tab is YouTube."
    assert browser.execute(BrowserTabCommand("list")).message == "Open tabs: YouTube, GitHub."
    assert "GitHub" in browser.execute(BrowserTabCommand("switch", "2", guide=True)).message
    assert "GitHub" in browser.execute(BrowserTabCommand("switch", "number two", guide=True)).message
    assert "GitHub" in browser.execute(BrowserTabCommand("switch", "next", guide=True)).message
    assert "2 open tabs" in browser.execute(BrowserTabCommand("switch", "3")).message
    assert not browser.execute(BrowserTabCommand("close", browser="firefox")).ok
