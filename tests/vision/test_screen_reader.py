from unittest.mock import MagicMock

from src.vision.atspi_locator import AtspiNodeBox
from src.vision.screen_locator import WindowInfo
from src.vision.screen_reader import ScreenReader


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
