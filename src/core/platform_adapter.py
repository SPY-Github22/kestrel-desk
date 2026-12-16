"""Host-neutral action contract for the shared command router."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Protocol

from src.core.intent_parser import ParsedIntent


@dataclass(frozen=True)
class CommandResult:
    ok: bool
    message: str
    speak: bool = True
    confirmation_required: bool = False
    action_payload: dict[str, Any] | None = None
    clarification_required: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"status": "ok" if self.ok else "error", **asdict(self)}


class PlatformAdapter(Protocol):
    def execute(self, action: str, arguments: dict[str, Any]) -> CommandResult | None:
        """Run an explicitly typed platform action and return its observed outcome."""
        ...

    def prepare(self, action: str, arguments: dict[str, Any]) -> CommandResult:
        """Read and bind the target of a future sensitive operation without mutating it."""
        ...


def platform_arguments(intent: ParsedIntent) -> dict[str, Any]:
    arguments = {"query": intent.query, "value": intent.value}
    if intent.browser_tab:
        arguments["browser_tab"] = asdict(intent.browser_tab)
    if intent.screen_mode:
        arguments["screen_mode"] = intent.screen_mode
    return arguments
