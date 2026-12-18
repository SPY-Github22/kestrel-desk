"""Private live notes storage and a focus-checked editor preview."""

from __future__ import annotations

import copy
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from PyQt6.QtCore import QCoreApplication, QMimeData, QObject, QThread, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QGuiApplication

from src.core.note_formatter import DiscussionNoteFormatter, NoteStats, format_footer, format_header
from src.vision.screen_locator import WindowInfo

logger = logging.getLogger(__name__)
_EDITORS = {"kwrite", "kate", "gedit", "mousepad", "notepad", "notepad++"}
_TAG = "application/x-mini-alexa-live-notes"


def _atomic_write(path: Path, text: str) -> None:
    """Commit a complete document to a private file, including its directory entry."""
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".notes-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


class NotesClipboard(QObject):
    """Temporarily lend text to the editor without overriding later clipboard changes."""

    _request = pyqtSignal(object)

    def __init__(self) -> None:
        super().__init__()
        app = QCoreApplication.instance()
        if app is not None:
            self.moveToThread(app.thread())
        self._request.connect(self._on_request)

    @pyqtSlot(object)
    def _on_request(self, work) -> None:
        action, rollback, done, result, guard = work
        if done.is_set():
            return
        value = None
        try:
            if isinstance(QCoreApplication.instance(), QGuiApplication):
                value = action(QGuiApplication.clipboard())
        except Exception:
            logger.debug("Could not transfer the live notes editor clipboard")
        finally:
            with guard:
                if done.is_set() and rollback is not None and value is not None:
                    rollback(QGuiApplication.clipboard(), value)
                else:
                    result.append(value)
                done.set()

    def _invoke(self, action, rollback=None):
        done = threading.Event()
        result = []
        guard = threading.Lock()
        work = (action, rollback, done, result, guard)
        if QThread.currentThread() == self.thread():
            self._on_request(work)
        else:
            self._request.emit(work)
            if not done.wait(0.8):
                with guard:
                    done.set()
        return result[0] if result else None

    def paste(self, text: str, focused: Callable[[], bool], send_keys: Callable[[], bool]) -> bool:
        token = os.urandom(16)

        def checkout(clipboard):
            mime = clipboard.mimeData()
            previous = QMimeData()
            bytes_read = 0
            if mime is not None:
                for mime_type in mime.formats():
                    data = mime.data(mime_type)
                    bytes_read += data.size()
                    if bytes_read > 8 * 1024 * 1024:
                        return None
                    previous.setData(mime_type, data)
            new = QMimeData()
            new.setText(text)
            new.setData(_TAG, token)
            clipboard.setMimeData(new)
            return previous

        def restore(clipboard, previous):
            mine = clipboard.mimeData()
            if mine is not None and bytes(mine.data(_TAG)) == token:
                clipboard.setMimeData(previous)

        if not focused():
            return False
        previous = self._invoke(checkout, restore)
        if previous is None:
            return False
        try:
            if not focused():
                return False
            sent = send_keys()
            if sent:
                time.sleep(0.25)  # Give the editor time to read the Wayland selection.
            return sent
        finally:
            self._invoke(lambda clipboard: restore(clipboard, previous))


class LiveNotesSession:
    """Own the durable document and a separate scratch buffer for the editor."""

    def __init__(
        self,
        window_lister: Callable[[], list[WindowInfo]],
        paste: Callable[[str, Callable[[], bool]], bool],
        notes_dir: Path | None = None,
        launch_editor: bool = True,
        can_preview: Callable[[], bool] | None = None,
    ) -> None:
        self._dir = notes_dir or Path.home() / "Documents" / "AlexaNotes"
        self._dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        now = datetime.now().astimezone()
        self._started = time.monotonic()
        self._formatter = DiscussionNoteFormatter()
        self._lock = threading.Lock()
        self._ui_lock = threading.Lock()
        self._halt = threading.Event()
        self._window_lister = window_lister
        self._can_preview = can_preview or (lambda: True)
        self._paste = paste
        self._editor_pid: int | None = None
        self._editor_class = ""
        self._editor_id = ""
        self._ui_thread: threading.Thread | None = None
        self._finalized = False
        self._document = format_header(now)
        self._pending = ""
        self._awaiting_write = ""
        stem = f"discussion_{now:%Y-%m-%d_%H-%M-%S}"
        for index in range(1000):
            filename = stem if index == 0 else f"{stem}_{index}"
            self.path = self._dir / f"{filename}.md"
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                continue
            os.close(fd)
            break
        else:
            raise OSError("Could not reserve a notes filename")
        self.shadow_path = self._dir / f".live_{self.path.name}"
        _atomic_write(self.shadow_path, self._document)
        _atomic_write(self.path, self._document)
        runtime = Path(os.environ.get("XDG_RUNTIME_DIR", tempfile.gettempdir()))
        if not os.access(runtime, os.W_OK):
            runtime = Path(tempfile.gettempdir())
        self._scratch = None
        if launch_editor:
            candidates = ("notepad", "notepad++") if os.name == "nt" else ("kwrite", "kate", "gedit", "mousepad")
            for name in candidates:
                binary = shutil.which(name)
                if not binary:
                    continue
                try:
                    preview = Path(tempfile.mkdtemp(prefix="minialexa-notes-", dir=runtime)) / f"{self.path.stem}.live.md"
                    _atomic_write(preview, self._document)
                    process = subprocess.Popen(
                        [binary, str(preview)], stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                    )
                except OSError:
                    continue
                self._scratch = preview
                self._editor_pid = process.pid
                self._editor_class = name
                self._ui_thread = threading.Thread(target=self._sync_editor, name="AlexaNotesPreview", daemon=True)
                self._ui_thread.start()
                break

    @property
    def has_editor(self) -> bool:
        return self._scratch is not None

    def append_transcript(self, text: str) -> list[str]:
        with self._lock:
            if self._finalized:
                return []
            lines = self._formatter.format_chunk(text)
            if not lines and not self._awaiting_write:
                return []
            if lines:
                addition = "\n".join(lines) + "\n"
                self._document += addition
                self._awaiting_write += addition
            _atomic_write(self.shadow_path, self._document)
            self._pending += self._awaiting_write
            self._awaiting_write = ""
            return lines

    def _focused(self) -> bool:
        if self._scratch is None or not self._can_preview():
            return False
        for window in self._window_lister():
            classes = {value.casefold().split(".")[-1] for value in (window.resource_name, window.resource_class)}
            if (
                window.is_normal_window and window.active and not window.minimized and window.internal_id
                and self._editor_class in classes and self._scratch.name in window.caption
                and (not self._editor_id or window.internal_id == self._editor_id)
                and (not self._editor_id or not self._editor_pid or not window.pid or window.pid == self._editor_pid)
            ):
                # Some editors reuse an existing PID. The unique preview basename
                # and the compositor window ID identify the actual editor buffer.
                self._editor_id = window.internal_id
                self._editor_pid = window.pid or self._editor_pid
                return True
        return False

    def _sync_editor(self) -> None:
        while not self._halt.wait(0.45):
            try:
                self.flush_ui()
            except Exception:
                logger.debug("Live notes preview could not be updated")
        try:
            self.flush_ui()
        except Exception:
            logger.debug("Live notes preview could not be finalized")

    def flush_ui(self) -> bool:
        with self._ui_lock:
            with self._lock:
                text = self._pending
            if not text or not self._focused() or not self._paste(text, self._focused):
                return False
            with self._lock:
                self._pending = self._pending[len(text):]
            return True

    def stop(self) -> tuple[Path, NoteStats]:
        with self._lock:
            if not self._finalized:
                footer = format_footer(time.monotonic() - self._started, self._formatter.stats)
                _atomic_write(self.path, self._document + footer)
                self._document += footer
                self._pending += self._awaiting_write + footer
                self._awaiting_write = ""
                self._finalized = True
                self.shadow_path.unlink(missing_ok=True)
            stats = copy.copy(self._formatter.stats)
        self._halt.set()
        return self.path, stats
