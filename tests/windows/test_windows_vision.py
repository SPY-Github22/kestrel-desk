from src.vision.atspi_locator import AtspiNodeBox
from src.vision.screen_locator import WindowInfo
from src.windows.windows_vision import WindowsScreenLocator


def test_windows_screen_locator_finds_uia_control_and_window():
    win = WindowInfo(
        caption="Google Chrome",
        resource_name="Chrome_WidgetWin_1",
        resource_class="Chrome_WidgetWin_1",
        x=100, y=50, width=1000, height=700,
        client_x=100, client_y=50, client_width=1000, client_height=700,
        minimized=False, active=True, internal_id="12345",
    )
    nodes = [
        AtspiNodeBox(name="New Tab", description="", role="tabitem", x=180, y=60, width=120, height=30, app_name="chrome"),
        AtspiNodeBox(name="Close", description="", role="button", x=1060, y=55, width=30, height=30, app_name="chrome"),
    ]
    loc = WindowsScreenLocator(window_lister=lambda: [win], uia_collector=lambda _h: nodes)

    tab_strip = loc.read_chrome_tabs(win)
    assert tab_strip is not None
    assert [t.title for t in tab_strip.tabs] == ["New Tab"]

    res = loc.locate("where is the close button")
    assert res.found is True
    assert res.reason == "uia"
    assert (res.x, res.y) == (1075, 70)
