"""Bind the shared router to KDE's existing action and confirmation handlers."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from src.core.intent_parser import ParsedIntent
from src.core.platform_adapter import CommandResult


class LinuxPlatformAdapter:
    def __init__(self, dispatch: Callable[[ParsedIntent, str, bool, bool], tuple[bool, str] | None]) -> None:
        self._dispatch = dispatch

    def execute(self, action: str, arguments: dict[str, Any]) -> CommandResult | None:
        parsed = arguments["parsed_intent"]
        if parsed.intent.name != action:
            return CommandResult(False, "The platform action does not match the parsed command.")
        result = self._dispatch(parsed, arguments["raw_text"], arguments["speak"], arguments["source"] == "voice")
        return CommandResult(*result) if result is not None else None

    def prepare(self, action: str, arguments: dict[str, Any]) -> CommandResult:
        # KDE tab, window, radio and pointer handlers bind confirmation to live
        # compositor objects and own their existing confirmation lifecycle.
        return CommandResult(False, "This Linux action requires its host confirmation handler.")
