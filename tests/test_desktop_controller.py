"""Unit tests for DesktopController (app launching and typing automation)."""

from unittest.mock import MagicMock, patch
import pytest

from src.desktop_controller import DesktopController


@pytest.fixture
def mock_uinput():
    ui = MagicMock()
    return ui


def test_launch_notepad_kwrite():
    controller = DesktopController()
    with patch("shutil.which", side_effect=lambda b: f"/usr/bin/{b}" if b == "kwrite" else None), \
         patch("subprocess.Popen") as mock_popen, \
         patch("time.sleep"):
        res = controller.launch_notepad()
        assert res is True
        mock_popen.assert_called_once_with(
            ["kwrite"],
            stdout=-3,
            stderr=-3,
            start_new_session=True,
        )


def test_launch_notepad_fallback_kate():
    controller = DesktopController()
    with patch("shutil.which", side_effect=lambda b: f"/usr/bin/{b}" if b == "kate" else None), \
         patch("subprocess.Popen") as mock_popen, \
         patch("time.sleep"):
        res = controller.launch_notepad()
        assert res is True
        mock_popen.assert_called_once_with(
            ["kate"],
            stdout=-3,
            stderr=-3,
            start_new_session=True,
        )


def test_launch_notepad_none_found():
    controller = DesktopController()
    with patch("shutil.which", return_value=None):
        res = controller.launch_notepad()
        assert res is False


def test_copy_to_clipboard_qt():
    mock_cb = MagicMock()
    mock_app = MagicMock()
    mock_app.clipboard.return_value = mock_cb

    controller = DesktopController()
    with patch("PyQt6.QtWidgets.QApplication.instance", return_value=mock_app):
        res = controller.copy_to_clipboard("Test message")
        assert res is True
        mock_cb.setText.assert_called_once_with("Test message")


def test_copy_to_clipboard_wl_copy_fallback():
    mock_proc = MagicMock()
    mock_proc.communicate.return_value = (b"", b"")

    controller = DesktopController()
    with patch("PyQt6.QtWidgets.QApplication.instance", return_value=None), \
         patch("shutil.which", side_effect=lambda b: "/usr/bin/wl-copy" if b == "wl-copy" else None), \
         patch("subprocess.Popen", return_value=mock_proc) as mock_popen:
        res = controller.copy_to_clipboard("Fallback message")
        assert res is True
        mock_popen.assert_called_once()
        mock_proc.communicate.assert_called_once_with(input=b"Fallback message", timeout=1.0)


def test_paste_uinput(mock_uinput):
    controller = DesktopController(uinput_device=mock_uinput)
    with patch("time.sleep"):
        res = controller.paste()
        assert res is True
        assert mock_uinput.write.call_count >= 4
        assert mock_uinput.syn.call_count >= 2


def test_type_text(mock_uinput):
    controller = DesktopController(uinput_device=mock_uinput)
    with patch.object(controller, "copy_to_clipboard", return_value=True) as mock_copy, \
         patch.object(controller, "paste", return_value=True) as mock_paste, \
         patch("time.sleep"):
        res = controller.type_text("Hello world")
        assert res is True
        mock_copy.assert_called_once_with("Hello world ")
        mock_paste.assert_called_once()


def test_press_key(mock_uinput):
    controller = DesktopController(uinput_device=mock_uinput)
    with patch("time.sleep"):
        res = controller.press_key("enter")
        assert res is True
        assert mock_uinput.write.call_count == 2


def test_press_key_invalid(mock_uinput):
    controller = DesktopController(uinput_device=mock_uinput)
    res = controller.press_key("nonexistent_key_123")
    assert res is False
    assert mock_uinput.write.call_count == 0


def test_close(mock_uinput):
    controller = DesktopController(uinput_device=mock_uinput)
    controller.close()
    mock_uinput.close.assert_called_once()
    assert controller._uinput is None
