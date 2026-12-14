"""JSON-safe entry points for the Chaquopy host."""

from __future__ import annotations

import json
import threading
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from src.core.command_router import CommandRouter
from src.core.intent_parser import IntentParser
from src.core.memory_store import MemoryStore
from src.core.note_formatter import DiscussionNoteFormatter, format_footer, format_header, split_note_stop
from src.core.platform_adapter import CommandResult


class KotlinPlatformAdapter:
    def __init__(self, callback: Any) -> None:
        self.callback = callback

    def _call(self, action: str, arguments: dict, prepare: bool) -> CommandResult:
        try:
            response = json.loads(str(self.callback.invoke(action, json.dumps(arguments), prepare)))
            return CommandResult(
                bool(response.get("ok")), str(response.get("message", "")),
                bool(response.get("speak", True)), action_payload=response.get("action_payload"),
            )
        except (ValueError, TypeError, AttributeError):
            return CommandResult(False, "The Android host could not complete that command.")

    def execute(self, action: str, arguments: dict) -> CommandResult:
        return self._call(action, arguments, False)

    def prepare(self, action: str, arguments: dict) -> CommandResult:
        return self._call(action, arguments, True)


class AndroidBridge:
    def __init__(self, callback: Any, data_directory: str, app_names: tuple[str, ...] = ()):
        root = Path(data_directory)
        self.memory = MemoryStore(str(root / "memory.db"))
        self.router = CommandRouter(KotlinPlatformAdapter(callback), self.memory, IntentParser(app_names))
        self._notes_lock = threading.Lock()
        self._formatter = DiscussionNoteFormatter()

    def process_text(self, transcript: str, source: str = "voice") -> dict:
        return self.router.process(transcript, source).to_dict()

    def capture_notes(self, text: str) -> dict:
        body, stop = split_note_stop(text)
        return {"lines": self.format_notes_chunk(body), "stop": stop}

    def format_notes_chunk(self, raw_text: str) -> list[str]:
        with self._notes_lock:
            return self._formatter.format_chunk(raw_text)

    def start_notes(self) -> str:
        with self._notes_lock:
            self._formatter = DiscussionNoteFormatter()
            return format_header(datetime.now().astimezone())

    def finish_notes(self, elapsed: float) -> dict:
        with self._notes_lock:
            return {"footer": format_footer(elapsed, self._formatter.stats), "stats": asdict(self._formatter.stats)}


_bridge: AndroidBridge | None = None


def initialize(callback, data_directory, app_names_json="[]"):
    global _bridge
    if _bridge is not None:
        _bridge.memory.close()
    _bridge = AndroidBridge(callback, str(data_directory), tuple(json.loads(str(app_names_json))))


def _get_bridge() -> AndroidBridge:
    if _bridge is None:
        raise RuntimeError("Initialize the Android bridge before use")
    return _bridge


def process_text(transcript: str, source: str = "voice") -> dict:
    return _get_bridge().process_text(transcript, source)


def process_json(transcript: str, source: str = "voice") -> str:
    return json.dumps(process_text(transcript, source), ensure_ascii=False)


def format_notes_chunk(raw_text: str) -> list[str]:
    return _get_bridge().format_notes_chunk(raw_text)


def notes_json(operation: str, text: str = "", elapsed: float = 0) -> str:
    bridge = _get_bridge()
    if operation == "start":
        return json.dumps({"header": bridge.start_notes()})
    if operation == "finish":
        return json.dumps(bridge.finish_notes(elapsed))
    return json.dumps(bridge.capture_notes(text), ensure_ascii=False)
