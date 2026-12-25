"""Platform-neutral command routing, consent, routines, and conversational state."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from src.core.conversation_context import ConversationContext
from src.core.intent_parser import IntentParser, IntentType, ParsedIntent, get_sassy_how_are_you_response, parse_confirmation_reply
from src.core.memory_store import MemoryStore
from src.core.note_formatter import note_command
from src.core.platform_adapter import CommandResult, PlatformAdapter, platform_arguments
from src.core.readback import choice_index, format_choices, looks_like_choice
from src.core.web_search import WebSearchClient, sanitize_untrusted_text
from src.core.web_targets import chrome_url


@dataclass(frozen=True)
class DeferredCommand:
    prompt: str
    execute: Callable[[], CommandResult]
    expires_at: float


@dataclass(frozen=True)
class DeferredChoice:
    prompt: str
    options: tuple[tuple[tuple[str, ...], Callable[[], CommandResult]], ...]
    expires_at: float


class CommandRouter:
    def __init__(
        self,
        adapter: PlatformAdapter,
        memory: MemoryStore,
        parser: IntentParser | None = None,
        context: ConversationContext | None = None,
        search: WebSearchClient | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.adapter = adapter
        self.memory = memory
        self.parser = parser or IntentParser()
        self.context = context or ConversationContext()
        self.search = search or WebSearchClient()
        self._clock = clock
        self._lock = threading.RLock()
        self._pending: DeferredCommand | None = None
        self._choice: DeferredChoice | None = None
        self._chain: dict[str, Any] | None = None

    def confirm(self, prompt: str, execute: Callable[[], CommandResult]) -> CommandResult:
        self._pending = DeferredCommand(prompt, execute, self._clock() + 15)
        return CommandResult(True, prompt, confirmation_required=True)

    def clear_follow_up(self) -> None:
        with self._lock:
            self._pending = None
            self._choice = None

    def ask_choice(
        self, question: str, options: list[tuple[str, tuple[str, ...], Callable[[], CommandResult]]],
    ) -> CommandResult:
        prompt = format_choices(question, [label for label, _, _ in options])
        self._choice = DeferredChoice(
            prompt, tuple((aliases, callback) for _, aliases, callback in options), self._clock() + 20,
        )
        return CommandResult(True, prompt, clarification_required=True)

    def process(self, text: str, source: str = "voice") -> CommandResult:
        with self._lock:
            if source == "notes" and note_command(text) != "stop":
                return CommandResult(False, "Discussion stays in the notes session.")
            pending, self._pending = self._pending, None
            choice, self._choice = self._choice, None
            if note_command(text):
                return self._route(text, source, 0)
            reply = parse_confirmation_reply(text)
            if choice:
                clean = self.parser.normalize(text)
                aliases = [names for names, _ in choice.options]
                index = choice_index(clean, aliases)
                if reply is not None or index is not None or looks_like_choice(clean, aliases):
                    if self._clock() > choice.expires_at:
                        return CommandResult(False, "That choice expired. Ask again.")
                    if reply is False:
                        return CommandResult(True, "Cancelled.")
                    if index is not None:
                        return choice.options[index][1]()
                    self._choice = choice
                    return CommandResult(True, choice.prompt, clarification_required=True)
            if pending and reply is not None:
                if self._clock() > pending.expires_at:
                    return CommandResult(False, "Confirmation expired. Ask again.")
                return pending.execute() if reply else CommandResult(True, "Cancelled.")
            if reply is not None and self.parser.parse(text).intent == IntentType.UNKNOWN:
                return CommandResult(False, "There is no action waiting for confirmation.")
            return self._route(text, source, 0)

    def _route(self, text: str, source: str, depth: int) -> CommandResult:
        routine = self.memory.get_routine(text)
        if routine is not None:
            if depth >= 2:
                return CommandResult(False, "Routine nesting limit reached.")
            return self._route(routine.command_chain, source, depth + 1)

        resolved = text if self.context.is_chrome_reference(text) else self.context.resolve_text(text)
        greeting = resolved.strip().casefold().strip(" .,!?")
        if greeting in {"hello", "hi", "hey", "hey alexa", "good morning", "good afternoon", "good evening"}:
            return CommandResult(True, "Hello! Ask what I can do to see the commands I support.")
        clauses = self.parser.split_chained_commands(text)
        if len(clauses) <= 1:
            clauses = self.parser.split_chained_commands(resolved)
        if len(clauses) > 1:
            previous = self._chain
            if self._chain is None:
                self._chain = {}
            try:
                if previous is None and (blocked := self._prepare_chain(clauses, source)) is not None:
                    return blocked
                for clause in clauses:
                    result = self._route(clause, source, depth)
                    if not result.ok or result.confirmation_required or result.clarification_required:
                        return result
                return result
            finally:
                self._chain = previous

        parsed = self.parser.parse(resolved)
        action = parsed.intent
        query = parsed.query or ""
        if action == IntentType.HELP:
            return self._execute("HELP", {"source": source})
        if action == IntentType.HOW_ARE_YOU:
            return CommandResult(True, get_sassy_how_are_you_response(query))
        if (shared := self.shared_action(parsed, source)) is not None:
            return shared
        if action in (IntentType.CLIPBOARD_READ, IntentType.CLIPBOARD_SEARCH):
            read = self._execute("CLIPBOARD_READ", {"source": source, "screen_fallback": action == IntentType.CLIPBOARD_READ})
            if not read.ok:
                return read
            copied = (read.action_payload or {}).get("text", "")
            if action == IntentType.CLIPBOARD_SEARCH:
                return CommandResult(*self.search.answer_clipboard_query(copied))
            prefix = "Visible screen text. " if (read.action_payload or {}).get("origin") == "screen" else ""
            return CommandResult(True, prefix + sanitize_untrusted_text(copied, max_chars=500), speak=False)

        arguments = {**platform_arguments(parsed), "source": source}
        if action == IntentType.OPEN_IN_CHROME:
            url = chrome_url(query)
            if url is None:
                return CommandResult(False, "Please specify a website name, domain, or HTTP(S) URL.")
            arguments["query"] = url
        name = action.name
        if action == IntentType.UNKNOWN:
            extra = self._extra(resolved)
            if extra is None:
                return CommandResult(False, "I didn't recognize that command.")
            name, slots = extra
            arguments.update(slots)

        confirmed = (
            action in {IntentType.RADIO_CONTROL, IntentType.WIFI_CONNECT, IntentType.BLUETOOTH_CONNECT,
                       IntentType.RUN_IN_TERMINAL, IntentType.CLICK_ON_SCREEN, IntentType.LOCK_SCREEN}
            or (action == IntentType.WINDOW_ACTION and query.startswith("close:"))
            or (action == IntentType.BROWSER_TAB and parsed.browser_tab and
                parsed.browser_tab.action == "close" and not parsed.browser_tab.guide)
            or name == "DIAL"
        )
        if confirmed:
            target = self.adapter.prepare(name, arguments)
            if not target.ok:
                return target
            frozen = {**arguments, "target": target.action_payload or {}, "confirmed": True}
            self._pending = DeferredCommand(target.message, lambda: self._execute(name, frozen), self._clock() + 10)
            return CommandResult(True, target.message, confirmation_required=True)

        result = self._execute(name, arguments)
        if result.ok and not (result.confirmation_required or result.clarification_required):
            app = "chrome" if action in (IntentType.OPEN_IN_CHROME, IntentType.BROWSER_TAB) else None
            if action == IntentType.OPEN_APP:
                app = query
            self.context.record_turn(
                text, name, query=parsed.query, app=app,
                target_action={
                    IntentType.OPEN_IN_CHROME: "open_site",
                    IntentType.BROWSER_TAB: "chrome_tab",
                    IntentType.OPEN_APP: "open",
                }.get(action),
            )
        return result

    def _prepare_chain(self, clauses: list[str], source: str) -> CommandResult | None:
        return None

    def shared_action(self, parsed: ParsedIntent, source: str) -> CommandResult | None:
        """Execute state and read-only actions that are identical on each host."""
        action, query = parsed.intent, parsed.query or ""
        if action == IntentType.SAVE_ROUTINE:
            trigger, _, commands = query.partition("||")
            return CommandResult(*self.memory.save_routine(trigger, commands))
        if action == IntentType.DELETE_ROUTINE:
            return CommandResult(*self.memory.delete_routine(query))
        if action == IntentType.LIST_ROUTINES:
            labels = ", ".join(entry.trigger for entry in self.memory.list_routines())
            return CommandResult(True, f"Saved routines: {labels}." if labels else "You have no saved routines yet.")
        if action == IntentType.RECALL_HISTORY:
            record, status = self.context.recall_turn(step_back=query == "prev")
            if record is not None:
                return CommandResult(True, f"You said: {record.raw_text}")
            message = (
                "That's as far back as I have in recent memory."
                if status == "oldest" else "I don't have any recent commands in memory yet."
            )
            return CommandResult(False, message)
        if action == IntentType.WEB_SEARCH:
            if source == "notes":
                return CommandResult(False, "Live notes stay offline.")
            return CommandResult(*self.search.answer_query(query))
        return None

    def dispatch_platform(self, parsed: ParsedIntent, source: str, **arguments: Any) -> CommandResult | None:
        """Forward a parsed action while allowing the host to supply its current UI context."""
        return self.adapter.execute(parsed.intent.name, {**platform_arguments(parsed), "source": source, **arguments})

    def _execute(self, action: str, arguments: dict[str, Any]) -> CommandResult:
        return self.adapter.execute(action, arguments) or CommandResult(False, "This action is unavailable on this device.")

    @staticmethod
    def _extra(text: str) -> tuple[str, dict[str, Any]] | None:
        clean = text.strip().lower().rstrip(".!?")
        if dial := re.fullmatch(r"(?:dial|call)\s+(\+?[0-9][0-9 ()-]{2,21})", clean):
            return "DIAL", {"number": re.sub("[^+0-9]", "", dial.group(1))}
        if torch := re.fullmatch(r"(?:turn|switch)\s+(on|off)\s+(?:the\s+)?(?:flashlight|torch)", clean):
            return "FLASHLIGHT", {"enabled": torch.group(1) == "on"}
        if re.fullmatch(r"(?:find|ring)\s+my\s+phone", clean):
            return "RING_PHONE", {}
        if re.fullmatch(r"(?:open|show)\s+do not disturb(?: settings)?", clean):
            return "DND_SETTINGS", {}
        return None
