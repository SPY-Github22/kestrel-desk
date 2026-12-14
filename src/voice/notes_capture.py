"""PCM segmentation and a dedicated ordered transcription worker for live notes."""

from __future__ import annotations

import logging
import queue
import threading
from collections import deque
from typing import Callable

import numpy as np

from src.core.note_formatter import clean_transcript, split_note_stop

logger = logging.getLogger(__name__)


class NotesCapture:
    def __init__(
        self, sample_rate: int, transcribe: Callable[[bytes, str], str], deliver: Callable[[str, bool], None],
        authorize_stop: Callable[[bytes], bool] | None = None,
    ):
        self._sample_rate = sample_rate
        self._transcribe = transcribe
        self._deliver = deliver
        self._authorize_stop = authorize_stop
        self._queue: queue.Queue[bytes | None] = queue.Queue()
        self._lock = threading.Lock()
        self._pre_roll: deque[bytes] = deque(maxlen=2)
        self._data = bytearray()
        self._silence = 0
        self._noise = 35.0
        self._stopping = False
        self._worker = threading.Thread(target=self._run, name="AlexaNotesTranscriber", daemon=True)
        self._worker.start()

    def feed(self, chunk: bytes) -> None:
        if not chunk:
            return
        samples = np.frombuffer(chunk, dtype=np.int16).astype(np.float32)
        rms = float(np.sqrt(np.mean(samples * samples)))
        with self._lock:
            if self._stopping:
                return
            speech = rms >= max(105.0, self._noise * 2.5)
            if not speech and not self._data:
                self._noise = min(200.0, self._noise * 0.96 + rms * 0.04)
                self._pre_roll.append(chunk)
                return
            if not self._data:
                self._data.extend(b"".join(self._pre_roll))
                self._pre_roll.clear()
            self._data.extend(chunk)
            self._silence = 0 if speech else self._silence + len(chunk)
            if self._silence >= self._sample_rate * 2 * 1.1 or len(self._data) >= self._sample_rate * 2 * 12:
                self._submit()

    def _submit(self) -> None:
        if self._data:
            self._queue.put(bytes(self._data))
            self._data.clear()
            self._silence = 0

    def finish(self) -> None:
        with self._lock:
            if not self._stopping:
                self._stopping = True
                self._submit()
                self._queue.put(None)
        if threading.current_thread() is not self._worker:
            self._worker.join()

    def _run(self) -> None:
        prompt = ""
        while (chunk := self._queue.get()) is not None:
            try:
                text = self._transcribe(chunk, prompt)
                text, stop = split_note_stop(text)
                if stop and self._authorize_stop is not None:
                    stop = self._authorize_stop(chunk)
                if text or stop:
                    self._deliver(text, stop)
                if stop:
                    return
                if text:
                    prompt = " ".join((prompt + " " + clean_transcript(text)).split()[-25:])
            except Exception:
                logger.exception("Live notes chunk processing failed")
