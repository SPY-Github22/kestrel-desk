"""JSON-safe entry points for the Chaquopy host."""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from src.core.command_router import CommandRouter
from src.core.intent_parser import IntentParser, IntentType, extract_device_target
from src.core.link_protocol import (
    action_signature, clipboard_action, compile_link_routine, compile_remote_actions, extract_online_task, parse_actions,
)
from src.core.memory_store import MemoryStore
from src.core.note_formatter import DiscussionNoteFormatter, format_footer, format_header, split_note_stop
from src.core.platform_adapter import CommandResult
from src.core.readback import format_readback
from src.core.reminder_schedule import ReminderSchedule
from src.core.screen_text import ScreenSnapshot, _dedupe_lines, _display_payload, answer_screen, first_screen_link, screen_errors
from src.core.web_targets import assess_url_safety, chrome_url, context_web_url, extract_first_url, peek_url_redirects
from src.core.voiceprint_import import decode_voiceprint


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


class AndroidRouter(CommandRouter):
    @staticmethod
    def _meet_code(text: str) -> str | None:
        text = text.strip().casefold()
        if re.fullmatch(r"[a-z]{3}-[a-z]{4}-[a-z]{3}", text):
            return text
        url = chrome_url(text)
        if not url:
            return None
        parts = urlsplit(url)
        code = parts.path.strip("/")
        if parts.scheme == "https" and parts.netloc == "meet.google.com" and re.fullmatch(r"[a-z]{3}-[a-z]{4}-[a-z]{3}", code):
            return code
        return None

    def _copied_meet_code(self) -> tuple[str | None, CommandResult | None]:
        response = super()._execute("CLIPBOARD_READ", {"screen_fallback": False})
        if not response.ok:
            return None, CommandResult(False, "Open Kestrel Desk and retry the Meet command so Android can read the copied code.")
        code = self._meet_code(str((response.action_payload or {}).get("text", "")))
        return (code, None) if code else (None, CommandResult(False, "Copy a valid Google Meet code or link first."))

    def _prepare_chain(self, clauses: list[str], source: str) -> CommandResult | None:
        parsed = [self.parser.parse(text) for text in clauses]
        is_meet = any(
            p.intent == IntentType.MEET_CONTROL or
            p.intent == IntentType.PASTE_COPIED and p.query == "meet" or
            p.intent == IntentType.OPEN_IN_CHROME and (url := chrome_url(p.query or "")) and urlsplit(url).hostname == "meet.google.com"
            for p in parsed
        )
        if is_meet and any(p.intent == IntentType.PASTE_COPIED for p in parsed):
            code, error = self._copied_meet_code()
            if error:
                return error
            self._chain["meet_code"] = code
        return None

    def _meet(self, action: str, arguments: dict[str, Any]) -> CommandResult:
        query = arguments.get("query")
        chain = self._chain if self._chain is not None else {}
        bound = chain.get("lobby", {})
        if action == "PASTE_COPIED":
            if query != "meet" and not chain.get("meet_code"):
                return super()._execute("PASTE_COPIED", {})
            code = chain.get("meet_code")
            if not code:
                code, error = self._copied_meet_code()
                if error:
                    return error
            result = super()._execute("MEET_PASTE", {"code": code})
            if result.ok:
                chain["lobby"] = result.action_payload or {}
            return result
        if query in {"both_off", "camera_off"}:
            result = super()._execute("MEET_MEDIA", {"query": query, "target": bound})
            if result.ok:
                chain["lobby"] = result.action_payload or {}
                chain["both_off"] = query == "both_off"
            return result
        if query not in {"join", "join_reference"}:
            return CommandResult(False, "Specify a Google Meet action.")
        preview = super()._execute("MEET_PREVIEW", {"target": bound})
        if not preview.ok:
            return preview
        target = preview.action_payload or {}
        if not isinstance(target.get("mic"), bool) or not isinstance(target.get("camera"), bool):
            return CommandResult(False, "I couldn't verify the microphone and camera in Google Meet.")

        if query == "join" and chain.get("both_off"):
            return super()._execute("MEET_JOIN", {"target": target}) if not target["mic"] and not target["camera"] else CommandResult(
                False, "The microphone or camera turned on. Ask me to prepare the meeting again.",
            )

        def join() -> CommandResult:
            execute = super(AndroidRouter, self)._execute
            if target["mic"] or target["camera"]:
                muted = execute("MEET_MEDIA", {"query": "both_off", "target": target})
                if not muted.ok:
                    return muted
            ready = execute("MEET_PREVIEW", {"target": target})
            verified = ready.action_payload or {}
            if not ready.ok:
                return ready
            if (verified.get("mic") is not False or verified.get("camera") is not False
                    or any(verified.get(key) != target.get(key) for key in ("window", "code"))):
                return CommandResult(False, "The lobby or media state changed. Ask me to join again.")
            return execute("MEET_JOIN", {"target": verified})

        return self.confirm(format_readback("join the current Google Meet with your mic and camera off"), join)

    def _snapshot(self, *, qr: bool = False) -> tuple[CommandResult, ScreenSnapshot | None]:
        result = super()._execute("SCREEN_SNAPSHOT", {"qr": qr})
        if not result.ok:
            return result, None
        data = result.action_payload or {}
        lines = _dedupe_lines(data.get("lines", []))
        controls = _dedupe_lines(data.get("controls", []), limit=12)
        payloads = [value for value in data.get("qr", []) if value.strip()]
        links = list(dict.fromkeys(link for line in [*lines, *controls] if (link := extract_first_url(line))))
        self.context.remember_screen_link(links[0] if links else None, payloads[0] if payloads else None)
        return result, ScreenSnapshot(
            data.get("app") or "the current app", data.get("title") or data.get("app") or "screen",
            lines, controls, screen_errors(lines), payloads, window_id=str(data.get("scope", "")), links=links,
        )

    def _read_screen(self, query: str, mode: str) -> CommandResult:
        if mode in {"pointer", "motion"}:
            return CommandResult(False, "Mouse tracking is unavailable on Android.")
        if mode == "history":
            return super()._execute("SCREEN_HISTORY", {})
        if self.parser.normalize(query) == "open google lens":
            return super()._execute("OPEN_IN_CHROME", {"query": "https://lens.google.com/"})
        result, snapshot = self._snapshot(qr=mode == "recognize" or bool(re.search(r"(?:qr|barcode)", query, re.I)))
        if snapshot is None:
            return result

        def answer(which: str, focus: str) -> CommandResult:
            if not super(AndroidRouter, self)._execute("SCREEN_UNLOCKED", {}).ok:
                return CommandResult(False, "Unlock the phone to read the screen.")
            return CommandResult(*answer_screen(
                snapshot, focus, mode=which, web_search=self.search,
                remember_link=self.context.remember_screen_link,
            ))

        if mode == "generic" and len(snapshot.visible_lines) >= 12:
            prompt = f"You're in {snapshot.app_name} ({snapshot.window_title}) with {len(snapshot.visible_lines)} lines."
            return self.ask_choice(f"{prompt} What should I read?", [
                ("Quick summary", ("summary", "quick summary", "summarize"), lambda: answer("summary", "")),
                ("All text", ("all", "all text", "everything", "read everything"), lambda: answer("full", "")),
                ("Errors", ("errors", "warnings"), lambda: answer("targeted", "errors")),
                ("Links", ("links", "urls"), lambda: answer("targeted", "links")),
            ])
        return answer(mode, query)

    def _link(self, action: str, query: str, mode: str) -> CommandResult:
        if not super()._execute("SCREEN_UNLOCKED", {}).ok:
            return CommandResult(False, "Unlock the phone first.")
        lowered = query.casefold()
        qr = bool(re.search(r"qr", lowered))
        previous = "previous link" in lowered or "before that" in lowered
        chrome_reference = self.context.is_chrome_reference(query)
        from_screen = "link on " in lowered
        scope = None

        def current() -> str | None:
            if chrome_reference:
                site = self.context.recent_chrome_site()
                return chrome_url(site) if site else None
            return self.context.recent_screen_link(qr_only=qr, previous=previous)

        direct = extract_first_url(query) if action == "CHECK_LINK_SAFETY" else None
        if not direct and action == "CHECK_LINK_SAFETY" and re.search(r"(?:clipboard|copied)", lowered):
            copied = super()._execute("CLIPBOARD_READ", {"screen_fallback": False})
            if not copied.ok:
                return copied
            data = str((copied.action_payload or {}).get("text", ""))
            direct = extract_first_url(data) or data
        if direct:
            self.context.remember_screen_link(direct)
        target = direct or (None if from_screen else current())
        if not target and not (previous or chrome_reference):
            result, snapshot = self._snapshot(qr=qr)
            if snapshot is None:
                return result
            scope = snapshot.window_id
            target = next(iter(snapshot.qr_payloads if qr else snapshot.links), None)
        if not target:
            return CommandResult(False, "I couldn't find a link or QR code to use.")

        report = assess_url_safety(target)
        if action == "CHECK_LINK_SAFETY":
            summary = report.summary()
            if mode == "redirects":
                summary += " " + peek_url_redirects(target)
            return CommandResult(True, f"{_display_payload(target)}. {summary}")
        url = context_web_url(target)
        if report.verdict == "unsafe" or url is None:
            return CommandResult(False, f"Link blocked. {report.summary()}")

        def open_checked() -> CommandResult:
            if scope is not None:
                result, snapshot = self._snapshot(qr=qr)
                choices = ((snapshot.qr_payloads if qr else snapshot.links) if snapshot else [])
                if not result.ok or snapshot is None or snapshot.window_id != scope or not choices or choices[0] != target:
                    return CommandResult(False, "The screen link changed. Ask again.")
            elif current() != target:
                return CommandResult(False, "That link changed. Ask again.")
            if not super(AndroidRouter, self)._execute("SCREEN_UNLOCKED", {}).ok:
                return CommandResult(False, "Unlock the phone first.")
            result = super(AndroidRouter, self)._execute("OPEN_IN_CHROME", {"query": url})
            if result.ok:
                self.context.record_turn(query, "OPEN_IN_CHROME", app="chrome", query=url, target_action="open_site")
            return result

        reason = ". ".join(report.reasons) + "." if report.verdict == "caution" else ""
        return self.confirm(format_readback(f"open the {urlsplit(url).hostname} link in Chrome", reason), open_checked)

    def _reminders(self) -> ReminderSchedule:
        result = super()._execute("DEVICE_ZONE", {})
        zone = str((result.action_payload or {}).get("zone", ""))
        try:
            timezone = ZoneInfo(zone)
        except (ValueError, KeyError):
            timezone = datetime.now().astimezone().tzinfo
        return ReminderSchedule(self.memory, timezone=timezone)

    def _reminder_action(self, action: str, query: str) -> CommandResult:
        reminders = self._reminders()
        if action == "REMINDER_SET":
            added = []
            ok, message = reminders.schedule(query, on_added=added.append)
            if not ok:
                return CommandResult(False, message)
            reminder_id = added[0]
            entry = next((item for item in self.memory.list_pending_reminders() if item.id == reminder_id), None)
            if entry is None:
                return CommandResult(False, "The reminder could not be saved.")
            alarm = super()._execute("REMINDER_ALARM_SET", {"id": entry.id, "due_ms": round(entry.due_at * 1000)})
            if not alarm.ok:
                reminders.cancel(str(entry.id))
                return alarm
            self.context.remember_reminder(entry.id)
            return CommandResult(True, " ".join(filter(None, (message, alarm.message))))
        if action == "REMINDER_LIST":
            return CommandResult(*reminders.list_pending())

        inferred = query in {"that reminder", "previous reminder"}
        if inferred:
            recent = self.context.recent_reminder(previous=query == "previous reminder")
            query = str(recent) if recent is not None else ""
        exact, matches = reminders.cancellation_matches(query)

        def cancel(reminder_id: int) -> CommandResult:
            ok, message = reminders.cancel(str(reminder_id))
            if ok:
                super(AndroidRouter, self)._execute("REMINDER_ALARM_CANCEL", {"id": reminder_id})
            return CommandResult(ok, message)

        if not matches:
            return CommandResult(False, "I couldn't find that pending reminder. Give me its label or number.")
        if len(matches) > 1:
            return self.ask_choice("Which reminder should I cancel?", [
                (label, aliases, lambda item=item: cancel(item.id))
                for item, (label, aliases) in zip(matches, reminders.cancellation_choices(matches))
            ])
        entry = matches[0]
        if inferred or not exact:
            return self.confirm(format_readback(f"cancel {reminders.cancellation_label(entry)}"), lambda: cancel(entry.id))
        return cancel(entry.id)

    def _execute(self, action: str, arguments: dict[str, Any]) -> CommandResult:
        if action in {"REMINDER_SET", "REMINDER_LIST", "REMINDER_CANCEL"}:
            return self._reminder_action(action, str(arguments.get("query") or ""))
        if action == "READ_SCREEN":
            return self._read_screen(str(arguments.get("query") or ""), str(arguments.get("screen_mode") or "generic"))
        if action in {"CHECK_LINK_SAFETY", "OPEN_CONTEXT_LINK"}:
            return self._link(action, str(arguments.get("query") or ""), str(arguments.get("screen_mode") or ""))
        if action in {"MEET_CONTROL", "PASTE_COPIED"}:
            return self._meet(action, arguments)
        return super()._execute(action, arguments)


class AndroidBridge:
    def __init__(self, callback: Any, data_directory: str, app_names: tuple[str, ...] = (), wake_word: str = "hey kestrel"):
        root = Path(data_directory)
        self.app_names = tuple(app_names)
        self.memory = MemoryStore(str(root / "memory.db"))
        self.router = AndroidRouter(
            KotlinPlatformAdapter(callback), self.memory, IntentParser(self.app_names, wake_word=wake_word),
        )
        self._notes_lock = threading.Lock()
        self._formatter = DiscussionNoteFormatter()

    def set_wake_word(self, wake_word: str) -> None:
        self.router.parser = IntentParser(self.app_names, wake_word=wake_word)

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


def initialize(callback, data_directory, app_names_json="[]", wake_word="hey kestrel"):
    global _bridge
    if _bridge is not None:
        _bridge.memory.close()
    _bridge = AndroidBridge(
        callback, str(data_directory), tuple(json.loads(str(app_names_json))), wake_word=str(wake_word or "hey kestrel"),
    )


def set_wake_word(wake_word: str) -> None:
    _get_bridge().set_wake_word(str(wake_word or "hey kestrel"))


def _get_bridge() -> AndroidBridge:
    if _bridge is None:
        raise RuntimeError("Initialize the Android bridge before use")
    return _bridge


def process_text(transcript: str, source: str = "voice") -> dict:
    return _get_bridge().process_text(transcript, source)


def process_json(transcript: str, source: str = "voice") -> str:
    return json.dumps(process_text(transcript, source), ensure_ascii=False)


def link_route_json(transcript: str, aliases_json: str = "[]") -> str:
    router = _get_bridge().router
    zone = router.adapter.execute("DEVICE_ZONE", {})
    try:
        timezone = ZoneInfo(str((zone.action_payload or {}).get("zone", "")))
    except (AttributeError, ValueError, KeyError):
        timezone = datetime.now().astimezone().tzinfo
    if queued := extract_online_task(transcript, datetime.now(timezone)):
        return json.dumps(dict(zip(("target", "command", "deadline"), queued)))
    target, command = extract_device_target(transcript, json.loads(aliases_json))
    return json.dumps({"target": target, "command": command})


def link_compile_json(transcript: str) -> str:
    router = _get_bridge().router

    def lookup(command: str) -> str | None:
        routine = router.memory.get_routine(command)
        return routine.command_chain if routine else None

    actions = compile_remote_actions(transcript, router.parser, lookup)
    return json.dumps([action.to_dict() for action in actions])


def link_routine_json(transcript: str, aliases_json: str) -> str:
    router = _get_bridge().router

    def lookup(command: str) -> str | None:
        routine = router.memory.get_routine(command)
        return routine.command_chain if routine else None

    plan = compile_link_routine(transcript, router.parser, lookup, json.loads(aliases_json))
    return json.dumps([{"target": target, "actions": [action.to_dict() for action in actions]} for target, actions in plan or []])


def clear_follow_up() -> None:
    _get_bridge().router.clear_follow_up()


def link_clipboard_json(text: str, use_link: bool = False) -> str:
    return json.dumps([clipboard_action(text, use_link=use_link).to_dict()])


def link_handoff_json() -> str:
    url = _get_bridge().router.context.recent_screen_link()
    return link_clipboard_json(url or "", True)


def link_action_hash_json(raw_actions: str) -> str:
    return action_signature(parse_actions(json.loads(raw_actions)))


def link_reminder_json(query: str, peer: str, operation_id: str) -> str:
    router = _get_bridge().router
    reminders = router._reminders()
    ok, message = reminders.schedule(query, remote_operation=(peer, operation_id))
    if not ok:
        return json.dumps({"ok": False, "message": message})
    entry = router.memory.linked_reminder(peer, operation_id, query)
    if entry is None:
        return json.dumps({"ok": False, "message": "The reminder could not be saved."})
    if entry.due_at <= time.time() or not any(item.id == entry.id for item in router.memory.list_pending_reminders()):
        return json.dumps({"ok": True, "message": "Reminder set."})
    alarm = router.adapter.execute("REMINDER_ALARM_SET", {"id": entry.id, "due_ms": round(entry.due_at * 1000)})
    return json.dumps({"ok": bool(alarm and alarm.ok), "message": "Reminder set." if alarm and alarm.ok else "Reminder saved. Android could not schedule its alarm."})


def reminder_event_json(event: str) -> str:
    store = _get_bridge().memory
    now = time.time()
    due = store.claim_due_reminders(now)
    if event == "boot":
        due = [entry for entry in due if now - entry.due_at <= 86400]
    return json.dumps({
        "due": [asdict(item) for item in due],
        "pending": [{"id": item.id, "due_ms": round(item.due_at * 1000)} for item in store.list_pending_reminders()],
    }, ensure_ascii=False)


def format_notes_chunk(raw_text: str) -> list[str]:
    return _get_bridge().format_notes_chunk(raw_text)


def notes_json(operation: str, text: str = "", elapsed: float = 0) -> str:
    bridge = _get_bridge()
    if operation == "start":
        return json.dumps({"header": bridge.start_notes()})
    if operation == "finish":
        return json.dumps(bridge.finish_notes(elapsed))
    if re.fullmatch(r"(?:hey\s+)?alexa[\s,]+stop(?:\s+listening)?\s+overall[.!?]*", text.strip(), re.I):
        return json.dumps({"lines": [], "stop": False, "pause_voice": operation == "append"})
    if operation == "append_untrusted":
        body, _ = split_note_stop(text)
        return json.dumps({"lines": bridge.format_notes_chunk(body), "stop": False}, ensure_ascii=False)
    return json.dumps(bridge.capture_notes(text), ensure_ascii=False)
