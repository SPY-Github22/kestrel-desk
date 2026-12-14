from dataclasses import replace
from unittest.mock import MagicMock

from PIL import Image

from src.vision.atspi_locator import AtspiNodeBox
from src.vision.screen_locator import KWinWindowProvider, WindowInfo, window_at_point
from src.vision.screen_reader import ScreenContextMonitor, ScreenReader, ScreenSnapshot, _dedupe_lines


def _win(title="Build Log — Konsole", app="konsole", active=True):
    return WindowInfo(
        caption=title,
        resource_name=app,
        resource_class=app,
        x=0,
        y=0,
        width=1280,
        height=720,
        client_x=0,
        client_y=0,
        client_width=1280,
        client_height=720,
        minimized=False,
        active=active,
    )


def test_screen_reader_summarizes_active_window_and_controls():
    nodes = [
        AtspiNodeBox(name="Build Output", description="", role="label", x=10, y=10, width=200, height=30, app_name="konsole"),
        AtspiNodeBox(name="Run Tests", description="", role="push button", x=20, y=50, width=80, height=30, app_name="konsole"),
    ]
    reader = ScreenReader(
        window_lister=lambda: [_win()],
        atspi_collector=lambda _hints: nodes,
        capture_fn=lambda _p: False,
    )
    ok, reply = reader.answer_question("what's on my screen")
    assert ok is True
    assert "konsole" in reply.lower()
    assert "Build Output" in reply
    assert "Run Tests" in reply


def test_screen_reader_extracts_errors_and_answers_targeted_questions():
    reader = ScreenReader(
        window_lister=lambda: [_win(title="Terminal", app="kitty")],
        atspi_collector=lambda _hints: [],
        capture_fn=lambda _p: True,
        ocr_fn=lambda _p: [
            "Compiling project...",
            "Error: ModuleNotFoundError: No module named 'yaml'",
            "Process exited with code 1",
        ],
    )
    ok, err_reply = reader.answer_question("what does that error say")
    assert ok is True
    assert "ModuleNotFoundError" in err_reply

    ok2, target_reply = reader.answer_question("what code did it exit with")
    assert ok2 is True
    assert "exited with code 1" in target_reply


def test_screen_reader_qr_and_duckduckgo_lookup():
    web = MagicMock()
    web.answer_query.return_value = (True, "YAML is a data serialization format.")
    reader = ScreenReader(
        window_lister=lambda: [_win()],
        atspi_collector=lambda _hints: [],
        capture_fn=lambda _p: True,
        ocr_fn=lambda _p: ["Error: yaml missing"],
        qr_fn=lambda _p: ["https://example.com/setup"],
    )
    ok_qr, qr_reply = reader.answer_question("scan qr code on my screen")
    assert ok_qr is True
    assert "https://example.com/setup" in qr_reply

    ok_lookup, lookup_reply = reader.answer_question("look up what's on my screen", web_search=web)
    assert ok_lookup is True
    assert lookup_reply == "YAML is a data serialization format."
    web.answer_query.assert_called_once()


def test_screen_context_tracker_records_unique_window_transitions():
    windows = [_win(title="Tab 1", app="chrome")]
    reader = ScreenReader(window_lister=lambda: windows, capture_fn=lambda _p: False)
    s1 = reader.record_window_change()
    s2 = reader.record_window_change()
    assert s1 is s2
    windows[0] = _win(title="Editor", app="kate")
    reader.record_window_change()
    assert [s.app_name for s in reader.recent_snapshots()] == ["chrome", "kate"]


def test_screen_reader_qr_safety_never_opens_links():
    reader = ScreenReader(
        window_lister=lambda: [_win()],
        atspi_collector=lambda _hints: [],
        capture_fn=lambda _p: True,
        ocr_fn=lambda _p: [],
        qr_fn=lambda _p: ["https://google.com@evil.com/steal"],
    )
    ok, reply = reader.check_link_safety("is that qr code safe")
    assert ok is True
    assert "Unsafe" in reply
    assert "userinfo spoofing" in reply


def test_kwin_cursor_and_batched_context(monkeypatch):
    provider = KWinWindowProvider()
    query = MagicMock(side_effect=[
        "[-9, 45]", "[null, 45]", "not json",
        '[{"caption": "Editor"}, [-9, 45], [{"caption": "Panel", "stackingOrder": 4}]]',
    ])
    monkeypatch.setattr(provider, "_run_kwin_query", query)
    assert provider.get_cursor_pos() == (-9, 45)
    assert "workspace.cursorPos.x" in query.call_args.args[0]
    assert "workspace.cursorPos.y" in query.call_args.args[0]
    assert provider.get_cursor_pos() is None
    assert provider.get_cursor_pos() is None
    active, point, under = provider.get_screen_context()
    assert active.caption == "Editor"
    assert point == (-9, 45)
    assert under[0].stacking_order == 4
    assert "workspace.activeWindow" in query.call_args.args[0]


def test_window_at_point_uses_stacking_order_and_visibility():
    active = replace(_win(), stacking_order=1)
    raised = replace(_win("Raised", active=False), stacking_order=2)
    hidden = replace(raised, stacking_order=3, minimized=True)
    overlay = replace(raised, caption="MiniAlexaPointerOverlay", stacking_order=4)
    dock = replace(raised, dock=True, stacking_order=5)
    other_desktop = replace(raised, on_current_desktop=False, stacking_order=6)
    dialog = replace(raised, normal_window=False, stacking_order=7)
    windows = [raised, active, hidden, overlay, dock, other_desktop, dialog]
    assert window_at_point(10, 10, windows) is raised
    assert window_at_point(1280, 10, windows) is None


def test_pointer_prefers_smallest_accessible_node_and_tracks_motion():
    state = {"point": (30, 30), "time": 10.0}
    capture = MagicMock()
    nodes = [
        AtspiNodeBox("Toolbar", "", "tool bar", 0, 10, 200, 100, app_name="konsole"),
        AtspiNodeBox("Run tests", "", "push button", 15, 20, 90, 50, app_name="konsole"),
        AtspiNodeBox("Other app", "", "button", 29, 29, 3, 3, app_name="firefox"),
    ]
    reader = ScreenReader(lambda: [_win()], lambda _hints: nodes, capture_fn=capture,
                          cursor_provider=lambda: state["point"], clock=lambda: state["time"])
    assert "Run tests" in reader.inspect_under_pointer()[1]
    state.update(point=(50, 30), time=10.5)
    assert not reader.update_pointer_state().moving
    state.update(point=(70, 30), time=11.0)
    pointer = reader.update_pointer_state()
    assert pointer.moving
    assert pointer.speed_px_per_sec == 40
    state.update(time=11.1)
    assert "moving near (70, 30)" in reader.inspect_under_pointer()[1]
    state.update(time=12.6)
    assert not reader.update_pointer_state().moving
    capture.assert_not_called()


def test_pointer_crops_360_by_120_and_remembers_ocr_url():
    def capture(path):
        Image.new("RGB", (1280, 720)).save(path)
        return True

    def ocr(path):
        with Image.open(path) as img:
            assert img.size == (360, 120)
        return ["Example website https://example.com/view"]

    remember = MagicMock()
    root = AtspiNodeBox("Window title", "", "frame", 0, 0, 1280, 720)
    reader = ScreenReader(lambda: [_win()], lambda _hints: [root], capture, ocr,
                          cursor_provider=lambda: (480, 300), remember_link=remember)
    ok, msg = reader.inspect_under_pointer()
    assert ok and "(480, 300)" in msg and "https://example.com/view" in msg
    remember.assert_called_once_with("https://example.com/view", None)


def test_pointer_remembers_accessible_link_address_without_ocr():
    remember = MagicMock()
    nodes = [AtspiNodeBox("Documentation", "", "link", 20, 20, 100, 26, url="https://example.com/docs")]
    capture = MagicMock()
    reader = ScreenReader(lambda: [_win()], lambda _hints: nodes, capture_fn=capture,
                          cursor_provider=lambda: (30, 30), remember_link=remember)
    assert "Documentation" in reader.inspect_under_pointer()[1]
    remember.assert_called_once_with("https://example.com/docs", None)
    capture.assert_not_called()


def test_history_tracks_title_changes_and_ignores_repeated_reading():
    windows = [_win("Browser", "chrome")]
    capture = MagicMock(return_value=False)
    reader = ScreenReader(lambda: windows, capture_fn=capture)
    assert reader.describe_history()[0] is False
    windows[0] = _win("Search results", "chrome")
    reader.update_pointer_state()
    assert capture.call_count == 0
    reader.capture_snapshot()
    reader.capture_snapshot()
    assert reader.describe_history() == (True, "Before this, you were in chrome (Browser).")
    assert len(reader.recent_snapshots()) == 2


def test_monitor_only_samples_metadata_and_stops_when_locked():
    import threading

    sampled = threading.Event()
    capture = MagicMock()
    locked = threading.Event()

    def sample():
        sampled.set()
        return _win(), (40, 60), [_win()]

    sampler = MagicMock(side_effect=sample)
    reader = ScreenReader(lambda: [], capture_fn=capture, context_sampler=sampler)
    monitor = ScreenContextMonitor(reader, is_locked=locked.is_set)
    try:
        monitor.start()
        assert sampled.wait(1)
        locked.set()
    finally:
        monitor.stop()
    sampler.assert_called_once()
    capture.assert_not_called()


def test_ocr_crops_client_area_cleans_junk_and_keeps_full_text_order():
    def capture(path):
        img = Image.new("RGB", (1280, 720), "red")
        img.paste("white", (3, 30, 1277, 717))
        img.save(path)
        return True

    def ocr(path):
        with Image.open(path) as img:
            assert img.size == (1274, 687)
            assert img.getpixel((0, 0)) == (255, 255, 255)
        return ["! * § ///", "a B C d E", "First sentence", "first sentence"] + [
            f"Visible row {i}" for i in range(60)
        ]

    win = replace(_win(), client_x=3, client_y=30, client_width=1274, client_height=687)
    reader = ScreenReader(lambda: [win], capture_fn=capture, ocr_fn=ocr)
    ok, full = reader.answer_question("read everything on my screen", mode="full")
    assert ok
    assert full.splitlines()[1:] == ["First sentence"] + [f"Visible row {i}" for i in range(60)]
    assert _dedupe_lines(["I/O error", "a = 1", "a | b | c", "@@@@hello####"]) == ["I/O error"]


def test_summary_selects_topical_lines_instead_of_first_three():
    lines = [
        "Home navigation and settings", "Privacy and account preferences", "Upcoming dates",
        "Build failure occurred in compiler", "Compiler logs explain build failure",
        "Investigate compiler error in failing build",
    ]
    reader = ScreenReader(lambda: [])
    snap = ScreenSnapshot("Konsole", "Build log", visible_lines=lines)
    _, summary = reader.answer_question("summarize my screen", mode="summary", snapshot=snap)
    assert all(line in summary for line in lines[3:])
    assert "Upcoming dates" not in summary


def test_client_crop_converts_logical_bounds_to_screenshot_pixels():
    def capture(path):
        img = Image.new("RGB", (1280, 720), "red")
        img.paste("white", (20, 60, 1260, 700))
        img.save(path)
        return True

    def ocr(path):
        with Image.open(path) as img:
            assert img.size == (1240, 640)
            assert img.getpixel((0, 0)) == (255, 255, 255)
        return ["Client area"]

    win = replace(_win(), width=640, height=360, client_x=10, client_y=30, client_width=620, client_height=320)
    reader = ScreenReader(lambda: [win], capture_fn=capture, ocr_fn=ocr, desktop_size_provider=lambda: (640, 360))
    assert reader.capture_snapshot().visible_lines == ["Client area"]
