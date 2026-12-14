"""Unit tests for ScreenLocator query interpretation and window target calculation."""

from unittest.mock import MagicMock

import pytest
from PIL import Image

from src.vision.browser_tabs import ChromePage
from src.vision.screen_locator import (
    OcrTargetFinder,
    OcrWordBox,
    ScreenLocator,
    ScreenQuery,
    WindowInfo,
    is_risky_target,
    match_ocr_target,
    parse_screen_query,
    parse_tesseract_tsv,
)


def _make_kwrite_window(
    x: float = 100,
    y: float = 100,
    width: float = 800,
    height: float = 600,
    titlebar_h: float = 28,
    active: bool = True,
    minimized: bool = False,
    stacking_order: int = 3,
) -> WindowInfo:
    return WindowInfo(
        caption="Untitled — KWrite",
        resource_class="org.kde.kwrite",
        resource_name="kwrite",
        x=x,
        y=y,
        width=width,
        height=height,
        client_x=x,
        client_y=y + titlebar_h,
        client_width=width,
        client_height=height - titlebar_h,
        minimized=minimized,
        active=active,
        dock=False,
        desktop_window=False,
        no_border=False,
        stacking_order=stacking_order,
        pid=1234,
        internal_id="{kwrite-uuid}",
    )


def test_wait_for_ui_target_uses_ocr_on_a_verified_document_only(monkeypatch):
    finder = MagicMock()
    provider = MagicMock()
    provider.get_desktop_size.return_value = (1920, 1080)
    locator = ScreenLocator(ocr_finder=finder, kwin_provider=provider)
    window = _make_kwrite_window()
    good = (window, ChromePage("https://meet.google.com/", ()))
    foreign = (window, ChromePage("https://other.example/", ()))
    pages = iter([foreign, good])
    monkeypatch.setattr(locator, "active_chrome_page", lambda *_: next(pages, good))
    finder.read_words.return_value = [
        OcrWordBox(word, 200 + index * 55, 170, 40, 15, 95)
        for index, word in enumerate("Enter a code or link".split())
    ]
    result = locator.wait_for_ui_target(
        ("Enter a code or link",), timeout_sec=1.5, roles=("entry",),
        accept_page=lambda _window, page: page.url == good[1].url,
    )
    assert result and result[1] is good[1] and result[2].control.point
    finder.read_words.assert_called_once()


def _make_chrome_window(active: bool = False, stacking_order: int = 2) -> WindowInfo:
    return WindowInfo(
        caption="Google Chrome",
        resource_class="google-chrome",
        resource_name="google-chrome",
        x=0,
        y=36,
        width=1920,
        height=1044,
        client_x=0,
        client_y=36,
        client_width=1920,
        client_height=1044,
        minimized=False,
        active=active,
        dock=False,
        desktop_window=False,
        no_border=False,
        stacking_order=stacking_order,
        pid=5678,
        internal_id="{chrome-uuid}",
    )


def test_parse_screen_query_actions_and_apps():
    cases = [
        ("where to click to close notepad", "close", "notepad"),
        ("how do i close the notepad", "close", "notepad"),
        ("find the close button on kwrite", "close", "notepad"),
        ("नोटपैड बंद करने के लिए कहाँ क्लिक करें", "close", "notepad"),
        ("minimize google chrome", "minimize", "chrome"),
        ("maximize firefox", "maximize", "firefox"),
        ("close this window", "close", None),
        ("where is the address bar in chrome", "address_bar", "chrome"),
        ("open new tab in browser", "new_tab", "browser"),
    ]
    for phrase, expected_action, expected_app in cases:
        parsed = parse_screen_query(phrase)
        assert parsed.action == expected_action, f"Action mismatch for '{phrase}': got {parsed.action}"
        assert parsed.app == expected_app, f"App mismatch for '{phrase}': got {parsed.app}"


def test_locate_kwrite_close_button_exact_breeze_coords():
    kwrite = _make_kwrite_window(x=200, y=80, width=900, height=700, titlebar_h=28)
    dock = WindowInfo(
        caption="",
        resource_class="plasmashell",
        resource_name="plasmashell",
        x=0,
        y=0,
        width=1920,
        height=52,
        client_x=0,
        client_y=0,
        client_width=1920,
        client_height=52,
        dock=True,
    )
    locator = ScreenLocator(
        window_lister=lambda: [dock, kwrite],
        window_raiser=lambda w: True,
        buttons_on_right="IAX",
    )

    loc = locator.locate("where to click to close notepad")
    assert loc.found is True
    assert loc.target_app == "Notepad"
    assert loc.action == "close"
    # Breeze close X center for 28px titlebar: fw - 15, fy + 14
    assert loc.x == 200 + 900 - 15
    assert loc.y == 80 + 14
    assert "close Notepad" in loc.speech


def test_locate_kwrite_maximize_and_minimize_buttons():
    kwrite = _make_kwrite_window(x=100, y=100, width=800, height=600, titlebar_h=28)
    locator = ScreenLocator(
        window_lister=lambda: [kwrite],
        window_raiser=lambda w: True,
        buttons_on_right="IAX",
    )

    loc_max = locator.locate("where to click to maximize notepad")
    assert loc_max.found is True
    assert loc_max.x == 100 + 800 - 39
    assert loc_max.y == 100 + 14

    loc_min = locator.locate("minimize notepad")
    assert loc_min.found is True
    assert loc_min.x == 100 + 800 - 63
    assert loc_min.y == 100 + 14


def test_locate_chrome_csd_close_and_address_bar():
    chrome = _make_chrome_window(active=True)
    locator = ScreenLocator(
        window_lister=lambda: [chrome],
        window_raiser=lambda w: True,
        buttons_on_right="IAX",
    )

    loc_close = locator.locate("close chrome")
    assert loc_close.found is True
    assert loc_close.x == 1920 - 18
    assert loc_close.y == 36 + 18

    loc_addr = locator.locate("where is the search bar in chrome")
    assert loc_addr.found is True
    assert loc_addr.y == 36 + 56


def test_locate_missing_app_returns_not_found():
    chrome = _make_chrome_window(active=True)
    locator = ScreenLocator(
        window_lister=lambda: [chrome],
        window_raiser=lambda w: True,
    )

    loc = locator.locate("where to click to close notepad")
    assert loc.found is False
    assert loc.reason == "not_found"
    assert "couldn't find an open notepad" in loc.speech.lower()


def test_locate_this_window_selects_active_non_overlay_window():
    overlay = WindowInfo(
        caption="MiniAlexaOverlay",
        resource_class="python",
        resource_name="python",
        x=830,
        y=40,
        width=260,
        height=95,
        client_x=830,
        client_y=40,
        client_width=260,
        client_height=95,
        active=False,
        stacking_order=9,
    )
    kwrite = _make_kwrite_window(x=50, y=60, width=700, height=500, active=True, stacking_order=4)
    chrome = _make_chrome_window(active=False, stacking_order=2)
    locator = ScreenLocator(
        window_lister=lambda: [overlay, chrome, kwrite],
        window_raiser=lambda w: True,
        buttons_on_right="IAX",
    )

    loc = locator.locate("where to click to close this window")
    assert loc.found is True
    assert loc.x == 50 + 700 - 15
    assert loc.y == 60 + 14


def test_locate_raises_background_window_when_obscured():
    chrome = _make_chrome_window(active=True, stacking_order=5)
    kwrite = _make_kwrite_window(x=300, y=200, width=800, height=500, active=False, stacking_order=2)
    raised = []

    def fake_raise(win: WindowInfo) -> bool:
        raised.append(win.internal_id)
        return True

    locator = ScreenLocator(
        window_lister=lambda: [chrome, kwrite],
        window_raiser=fake_raise,
        buttons_on_right="IAX",
    )

    loc = locator.locate("close notepad", bring_to_front=True)
    assert loc.found is True
    assert raised == ["{kwrite-uuid}"]
    assert loc.x == 300 + 800 - 15
    assert loc.y == 200 + 14


def test_locate_generic_app_by_caption_or_class():
    vlc = WindowInfo(
        caption="VLC media player",
        resource_class="vlc",
        resource_name="vlc",
        x=120,
        y=90,
        width=1000,
        height=650,
        client_x=120,
        client_y=118,
        client_width=1000,
        client_height=622,
        active=True,
        stacking_order=3,
    )
    locator = ScreenLocator(
        window_lister=lambda: [vlc],
        window_raiser=lambda w: True,
        buttons_on_right="IAX",
    )
    loc = locator.locate("where to click to close vlc")
    assert loc.found is True
    assert loc.x == 120 + 1000 - 15
    assert loc.y == 90 + 14


def test_locate_left_side_close_button_and_narrow_window_clamp():
    tiny_kwrite = _make_kwrite_window(x=50, y=50, width=70, height=50, titlebar_h=28)

    # Close button placed on left side
    locator_left = ScreenLocator(
        window_lister=lambda: [tiny_kwrite],
        window_raiser=lambda w: True,
        buttons_on_left="XIA",
        buttons_on_right="",
    )
    loc_left = locator_left.locate("close notepad")
    assert loc_left.found is True
    assert loc_left.x == 50 + 15
    assert loc_left.y == 50 + 14

    # Narrow window clamps minimize button safely within left boundary
    locator_right = ScreenLocator(
        window_lister=lambda: [tiny_kwrite],
        window_raiser=lambda w: True,
        buttons_on_left="M",
        buttons_on_right="IAX",
    )
    loc_min = locator_right.locate("minimize notepad")
    assert loc_min.found is True
    assert loc_min.x >= 50 + 6
    assert loc_min.x <= 50 + 70 - 6


def test_locate_empty_query_or_empty_desktop_handles_gracefully():
    locator_empty = ScreenLocator(window_lister=lambda: [], window_raiser=lambda w: True)
    res = locator_empty.locate("")
    assert res.found is False
    assert res.reason == "no_windows"


def test_locate_firefox_csd_and_open_app_launcher():
    firefox = WindowInfo(
        caption="Mozilla Firefox",
        resource_class="firefox",
        resource_name="firefox",
        x=4,
        y=40,
        width=1912,
        height=1036,
        client_x=4,
        client_y=40,
        client_width=1912,
        client_height=1036,
        active=False,
        stacking_order=2,
        internal_id="{ff-uuid}",
    )
    bottom_dock = WindowInfo(
        caption="",
        resource_class="plasmashell",
        resource_name="plasmashell",
        x=408,
        y=1008,
        width=1103,
        height=72,
        client_x=408,
        client_y=1008,
        client_width=1103,
        client_height=72,
        dock=True,
    )
    tiny_tooltip = WindowInfo(
        caption="",
        resource_class="",
        resource_name="",
        x=944,
        y=67,
        width=43,
        height=26,
        client_x=944,
        client_y=67,
        client_width=43,
        client_height=26,
        active=False,
        stacking_order=9,
    )
    locator = ScreenLocator(
        window_lister=lambda: [tiny_tooltip, bottom_dock, firefox],
        window_raiser=lambda w: True,
    )

    loc_ff = locator.locate("where i can close firefox", bring_to_front=True)
    assert loc_ff.found is True
    assert loc_ff.target_app == "Firefox"
    assert loc_ff.window.internal_id == "{ff-uuid}"
    assert loc_ff.x == 4 + 1912 - 22
    assert loc_ff.y == 40 + 22

    # Tiny tooltip should never be picked as "this window"
    loc_this = locator.locate("where to click to close this window")
    assert loc_this.window.internal_id == "{ff-uuid}"

    # "where to click to open notepad" points to bottom dock Application Launcher
    loc_open = locator.locate("where to click to open notepad")
    assert loc_open.found is True
    assert loc_open.action == "open"
    assert loc_open.x == 408 + 30
    assert loc_open.y == 1008 + 36


def test_locate_ignores_active_terminal_whose_title_mentions_target_app():
    # Reproduces Kitty/fish setting window caption to running CLI command:
    # '~: .venv/bin/python -m src.cli "where to close firefox" - fish'
    kitty_active = WindowInfo(
        caption='~: .venv/bin/python -m src.cli "where to close firefox" - fish',
        resource_class="kitty",
        resource_name="kitty",
        x=962,
        y=40,
        width=954,
        height=1036,
        client_x=962,
        client_y=68,
        client_width=954,
        client_height=1008,
        active=True,
        stacking_order=5,
        internal_id="{kitty-uuid}",
    )
    firefox_tiled = WindowInfo(
        caption="Original profile — Mozilla Firefox",
        resource_class="firefox",
        resource_name="firefox",
        x=4,
        y=40,
        width=954,
        height=1036,
        client_x=4,
        client_y=40,
        client_width=954,
        client_height=1036,
        active=False,
        stacking_order=2,
        internal_id="{ff-uuid}",
    )
    locator = ScreenLocator(
        window_lister=lambda: [kitty_active, firefox_tiled],
        window_raiser=lambda w: True,
    )

    loc = locator.locate("where to close firefox", bring_to_front=True)
    assert loc.found is True
    assert loc.window.internal_id == "{ff-uuid}"
    assert loc.x == 4 + 954 - 22
    assert loc.y == 40 + 22

    # When querying terminal directly, terminal still matches cleanly
    loc_term = locator.locate("where to close terminal", bring_to_front=False)
    assert loc_term.window.internal_id == "{kitty-uuid}"
    assert loc_term.x == 962 + 954 - 15
    assert loc_term.y == 40 + 14


def test_ocr_tsv_parsing_phrase_merge_and_screen_locator_integration():
    sample_tsv = (
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
        "5\t1\t1\t1\t1\t1\t200\t30\t120\t28\t92\tChatGPT\n"
        "5\t1\t1\t1\t1\t2\t400\t30\t80\t28\t89\tNew\n"
        "5\t1\t1\t1\t1\t3\t492\t30\t70\t28\t91\tTab\n"
        "5\t1\t2\t1\t2\t1\t1600\t600\t100\t32\t88\tDelete\n"
    )
    boxes = parse_tesseract_tsv(sample_tsv, offset_x=4, offset_y=40, scale=2.0)
    assert len(boxes) == 4
    # 'ChatGPT' left=200/2+4=104, width=120/2=60 -> cx=134; top=30/2+40=55, h=14 -> cy=62
    m_single = match_ocr_target("chatgpt", boxes)
    assert m_single is not None
    assert m_single.cx == 134
    assert m_single.cy == 62

    # Multi-word phrase merging ("New" + "Tab")
    m_phrase = match_ocr_target("new tab", boxes)
    assert m_phrase is not None
    assert m_phrase.text == "New Tab"
    assert m_phrase.x == 4 + 200
    assert m_phrase.width == round((492 + 70 - 400) / 2.0)

    # Full ScreenLocator integration using fake capture + fake TSV
    firefox = WindowInfo(
        caption="Mozilla Firefox",
        resource_class="firefox",
        resource_name="firefox",
        x=4,
        y=40,
        width=1912,
        height=1036,
        client_x=4,
        client_y=40,
        client_width=1912,
        client_height=1036,
        active=True,
        internal_id="{ff-1}",
    )

    def fake_capture(out_path: str) -> bool:
        Image.new("RGB", (1920, 1080), (24, 24, 28)).save(out_path)
        return True

    finder = OcrTargetFinder(screen_capturer=fake_capture, ocr_runner=lambda _p: sample_tsv)
    locator = ScreenLocator(
        window_lister=lambda: [firefox],
        window_raiser=lambda _w: True,
        ocr_finder=finder,
    )

    loc = locator.locate("where is ChatGPT tab in firefox")
    assert loc.found is True
    assert loc.action == "ocr_text"
    assert loc.x == 134
    assert loc.y == 62
    assert "ChatGPT" in loc.description

    # Nonexistent label with no app specified must cleanly fail instead of clicking center
    loc_miss = locator.locate("click NonexistentButton")
    assert loc_miss.found is False
    assert loc_miss.reason == "not_found"


def test_is_risky_target_classification():
    assert is_risky_target("close", "Firefox: Close button") is True
    assert is_risky_target("ocr_text", "Screen: 'Delete Account'") is True
    assert is_risky_target("ocr_text", "Firefox: 'Submit Order'") is True
    assert is_risky_target("ocr_text", "Firefox: 'ChatGPT'") is False
    assert is_risky_target("open", "Application Launcher") is False


def test_ocr_offscreen_window_bounds_fall_back_safely():
    from PIL import Image
    from src.vision.screen_locator import OcrTargetFinder

    seen_sizes = []

    def fake_capture(out_path: str) -> bool:
        Image.new("RGB", (1920, 1080), (24, 24, 28)).save(out_path)
        return True

    def fake_ocr(proc_path: str) -> str:
        with Image.open(proc_path) as im:
            seen_sizes.append(im.size)
        return "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n5\t1\t1\t1\t1\t1\t100\t100\t80\t24\t95\tSave\n"

    finder = OcrTargetFinder(screen_capturer=fake_capture, ocr_runner=fake_ocr)
    off_left = WindowInfo(
        caption="Firefox",
        resource_class="firefox",
        resource_name="firefox",
        x=-900,
        y=100,
        width=800,
        height=600,
        client_x=-900,
        client_y=100,
        client_width=800,
        client_height=600,
        internal_id="{off-left}",
    )
    off_right = WindowInfo(
        caption="Firefox",
        resource_class="firefox",
        resource_name="firefox",
        x=2000,
        y=100,
        width=800,
        height=600,
        client_x=2000,
        client_y=100,
        client_width=800,
        client_height=600,
        internal_id="{off-right}",
    )

    hit_l = finder.find_text("Save", window=off_left)
    hit_r = finder.find_text("Save", window=off_right)
    assert hit_l is not None and hit_r is not None
    assert seen_sizes == [(3840, 2160), (3840, 2160)]


def test_screen_locator_prefers_atspi_before_ocr_fallback():
    from unittest.mock import MagicMock
    from src.vision.atspi_locator import AtspiNodeBox, AtspiTargetFinder

    firefox = _make_chrome_window()
    firefox.resource_class = "firefox"
    firefox.resource_name = "firefox"

    mock_ocr = MagicMock()
    a11y = AtspiTargetFinder(
        auto_enable_bus=False,
        node_collector=lambda _apps: [
            AtspiNodeBox("", "Extensions", "push button", 1720, 52, 28, 28, app_name="firefox"),
        ],
    )
    locator = ScreenLocator(
        window_lister=lambda: [firefox],
        window_raiser=lambda _w: True,
        ocr_finder=mock_ocr,
        atspi_finder=a11y,
    )

    loc = locator.locate("where is extensions icon in firefox")
    assert loc.found is True
    assert loc.action == "a11y_widget"
    assert (loc.x, loc.y) == (1734, 66)
    mock_ocr.find_text.assert_not_called()




