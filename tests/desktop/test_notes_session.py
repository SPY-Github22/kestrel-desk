import os
from pathlib import Path
from unittest.mock import MagicMock, patch

from src.desktop.notes_session import LiveNotesSession
from src.vision.screen_locator import WindowInfo


def test_private_notes_persist_and_preview_catches_up_without_touching_editor_file(tmp_path):
    notes_dir = tmp_path / "AlexaNotes"
    windows = []
    pasted = []
    def paste(text, verify):
        assert verify()
        pasted.append(text)
        return True

    with patch("src.desktop.notes_session.shutil.which", return_value="/usr/bin/kwrite"), \
         patch("src.desktop.notes_session.subprocess.Popen", return_value=MagicMock(pid=101)), \
         patch("src.desktop.notes_session.threading.Thread"):
        session = LiveNotesSession(lambda: windows, paste, notes_dir=notes_dir)

    preview = session._scratch
    initial_preview = preview.read_text()
    session.append_transcript("We need to test the build.")
    session.append_transcript("We decided to ship on Friday.")
    assert pasted == []
    assert "**Action:**" in session.shadow_path.read_text()
    assert "**Action:**" not in session.path.read_text()
    assert preview.read_text() == initial_preview
    assert os.stat(notes_dir).st_mode & 0o777 == 0o700
    assert os.stat(session.shadow_path).st_mode & 0o777 == 0o600

    editor = WindowInfo(
        f"{preview.name} — KWrite", "org.kde.kwrite", "kwrite",
        0, 0, 800, 600, 0, 0, 800, 600, active=True, internal_id="editor", pid=202,
    )
    windows.append(editor)
    assert session.flush_ui()
    assert len(pasted) == 1 and "**Action:**" in pasted[0] and "**Decision:**" in pasted[0]
    assert not session.flush_ui()
    editor.active = False
    session.append_transcript("Can we verify on Android?")
    assert not session.flush_ui()

    path, stats = session.stop()
    assert stats.pointers == 3 and stats.actions == stats.decisions == stats.questions == 1
    assert "Can we verify on Android?" in path.read_text()
    assert "**Summary:**" in path.read_text()
    assert not session.shadow_path.exists()
    assert preview.read_text() == initial_preview
    assert session.stop() == (path, stats)


def test_restart_recovers_committed_shadow_without_reusing_name(tmp_path):
    first = LiveNotesSession(lambda: [], MagicMock(), tmp_path, launch_editor=False)
    first.append_transcript("We agreed on the API.")
    second = LiveNotesSession(lambda: [], MagicMock(), tmp_path, launch_editor=False)
    assert first.path != second.path
    assert "We agreed on the API" in first.shadow_path.read_text()
    second.stop()


def test_qt_clipboard_preview_restores_existing_mime_and_does_not_override_new_copy():
    from PyQt6.QtCore import QMimeData
    from PyQt6.QtWidgets import QApplication
    from src.desktop.notes_session import NotesClipboard

    app = QApplication.instance() or QApplication(["mini-alexa", "-platform", "offscreen"])
    clipboard = app.clipboard()
    old = QMimeData()
    old.setText("user text")
    old.setData("application/x-mini-test", b"preserved")
    clipboard.setMimeData(old)
    preview = NotesClipboard()
    with patch("src.desktop.notes_session.time.sleep"):
        assert preview.paste("private note", lambda: True, lambda: clipboard.text() == "private note")
        assert clipboard.text() == "user text"
        assert bytes(clipboard.mimeData().data("application/x-mini-test")) == b"preserved"

        def copy_new():
            clipboard.setText("copied while pasting")
            return True

        assert preview.paste("second note", lambda: True, copy_new)
        assert clipboard.text() == "copied while pasting"
