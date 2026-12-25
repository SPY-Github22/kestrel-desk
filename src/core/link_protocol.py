"""Kestrel Link's typed commands, pairing invitations, and application frames.

An authenticated TLS session supplies the sender identity and record integrity.
Operation IDs identify application work across sessions.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import UUID, uuid4

from src.core.intent_parser import IntentParser, IntentType, extract_device_target, split_link_steps
from src.core.reminder_schedule import parse_reminder_time
from src.core.web_targets import assess_url_safety, extract_first_url

VERSION = 1
FRAME_LIMIT = 65_536
MAX_STEPS = 12
MAX_TASK_AGE = 7 * 86_400
QUERY_LIMIT = 16_384

_IMMEDIATE = frozenset({
    "BATTERY_STATUS", "SYSTEM_TIME", "SYSTEM_STATUS", "SYSTEM_VOLUME",
    "PLAY", "PAUSE", "PLAY_PAUSE", "NEXT", "PREVIOUS", "VOLUME_UP", "VOLUME_DOWN",
    "SET_VOLUME", "MUTE", "UNMUTE", "WHAT_IS_PLAYING", "RING_DEVICE", "FLASHLIGHT",
    "CLIPBOARD_PUSH", "LINK_PUSH", "NOTE_PUSH", "OPEN_APP", "REMINDER_SET", "TIMER_SET",
})
_CONFIRM = frozenset({"LOCK_SCREEN", "WINDOW_ACTION", "CLICK_ON_SCREEN", "RADIO_CONTROL", "DIAL"})
_QUERY_REQUIRED = frozenset({
    "OPEN_APP", "WINDOW_ACTION", "CLICK_ON_SCREEN", "RADIO_CONTROL", "DIAL", "FLASHLIGHT",
    "REMINDER_SET", "CLIPBOARD_PUSH", "LINK_PUSH", "NOTE_PUSH",
})
_APP_NAME = re.compile(r"[^\W][\w .+&()'-]{0,79}", re.UNICODE)
_TOKEN = re.compile(r"[A-Za-z0-9_-]{22}")
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")
_HOST = re.compile(r"[A-Z0-9._:%-]{1,253}", re.I)
_FRAME_TYPES = frozenset({"exec", "reply", "presence", "wake_claim", "tasks", "task_reply"})
_ONLINE_TASK = re.compile(r"^when\s+(?:my\s+)?(.+?)\s+comes?\s+online\s*[, :]\s*(.+)$", re.I)
_BEFORE = re.compile(r"^before\s+([^,]+),\s*(.+)$", re.I)


def new_id() -> str:
    return str(uuid4())


def check_id(value: object) -> str:
    if not isinstance(value, str) or len(value) != 36:
        raise ValueError("Invalid operation or device ID.")
    parsed = UUID(value)
    if parsed.version != 4 or str(parsed) != value:
        raise ValueError("Invalid operation or device ID.")
    return value


def canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Repeated link field.")
        result[key] = value
    return result


def decode_json(raw: str | bytes) -> dict:
    if not isinstance(raw, (str, bytes)) or len(raw) > FRAME_LIMIT:
        raise ValueError("Link message is too large.")
    if isinstance(raw, str) and len(raw.encode("utf-8")) > FRAME_LIMIT:
        raise ValueError("Link message is too large.")
    try:
        result = json.loads(raw, object_pairs_hook=_unique_fields)
    except (RecursionError, UnicodeError) as exc:
        raise ValueError("Invalid link message.") from exc
    if not isinstance(result, dict):
        raise ValueError("Expected a link message object.")
    return result


@dataclass(frozen=True)
class PairingInvitation:
    host: str
    port: int
    cert_fp: str
    pair_token: str

    def __post_init__(self) -> None:
        if not _HOST.fullmatch(self.host) or not 1 <= self.port <= 65534:
            raise ValueError("Invalid link address.")
        if not _FINGERPRINT.fullmatch(self.cert_fp) or not _TOKEN.fullmatch(self.pair_token):
            raise ValueError("Invalid pairing credential.")

    def uri(self) -> str:
        args = urlencode(dict(host=self.host, port=self.port, cert_fp=self.cert_fp, pair_token=self.pair_token))
        return f"kestrel://pair?{args}"

    @classmethod
    def parse(cls, raw: str) -> PairingInvitation:
        url = urlsplit(raw)
        if url.scheme != "kestrel" or url.netloc != "pair" or url.path or url.fragment:
            raise ValueError("Invalid link invitation.")
        fields = parse_qsl(url.query, strict_parsing=True, max_num_fields=4)
        values = dict(fields)
        if values.keys() != {"host", "port", "cert_fp", "pair_token"}:
            raise ValueError("Incomplete link invitation.")
        return cls(values["host"], int(values["port"]), values["cert_fp"], values["pair_token"])


@dataclass(frozen=True)
class LinkAction:
    name: str
    query: str | None = None
    value: int | None = None

    def to_dict(self) -> dict:
        return {"name": self.name, "query": self.query, "value": self.value}

    @classmethod
    def parse(cls, raw: object) -> LinkAction:
        if not isinstance(raw, dict) or set(raw) != {"name", "query", "value"}:
            raise ValueError("Invalid remote action.")
        action = cls(raw["name"], raw["query"], raw["value"])
        action.validate()
        return action

    def validate(self) -> None:
        if not isinstance(self.name, str) or classify_remote_risk(self.name) == "forbidden":
            raise ValueError("That action is unavailable over Kestrel Link.")
        if self.query is not None and (
            not isinstance(self.query, str) or len(self.query) > QUERY_LIMIT or "\0" in self.query
        ):
            raise ValueError("Invalid remote action text.")
        if self.value is not None and (type(self.value) is not int or not 0 <= self.value <= 86_400):
            raise ValueError("Invalid remote action value.")
        if self.name in _QUERY_REQUIRED and not (self.query or "").strip():
            raise ValueError("That action requires a target.")
        if self.name == "OPEN_APP" and not _APP_NAME.fullmatch(self.query or ""):
            raise ValueError("Choose an installed app by name.")
        if self.name == "LINK_PUSH" and assess_url_safety(self.query or "").verdict != "safe":
            raise ValueError("That link could not be shared safely.")
        if self.name == "FLASHLIGHT" and self.query not in {"on", "off"}:
            raise ValueError("Say whether to turn the flashlight on or off.")
        if self.name == "SET_VOLUME" and (self.value is None or self.value > 100):
            raise ValueError("Volume must be between 0 and 100.")


def classify_remote_risk(intent_name: str) -> str:
    if intent_name in _IMMEDIATE:
        return "immediate"
    if intent_name in _CONFIRM:
        return "confirm"
    return "forbidden"


def compile_remote_actions(
    text: str, parser: IntentParser, lookup_routine: Callable[[str], str | None],
) -> tuple[LinkAction, ...]:
    """Expand only on the originating device, then validate every typed step."""
    actions: list[LinkAction] = []

    def expand(command: str, depth: int) -> None:
        if depth > MAX_STEPS or len(actions) >= MAX_STEPS:
            raise ValueError("That linked routine has too many steps.")
        routine = lookup_routine(command)
        if routine is not None:
            expand(routine, depth + 1)
            return
        clauses = split_link_steps(command)
        if len(clauses) <= 1:
            clauses = parser.split_chained_commands(command)
        if len(clauses) > 1:
            for clause in clauses:
                expand(clause, depth + 1)
            return
        clean = parser.normalize(command)
        parsed = parser.parse(command, allow_song_fallback=False)
        if extract_device_target(command)[0] is not None and parsed.intent is not IntentType.RING_DEVICE:
            raise ValueError("Choose one linked device per command, or issue each targeted step separately.")
        torch = re.fullmatch(r"(?:turn|switch) (?:(on|off) (?:the )?flashlight|(?:the )?flashlight (on|off))", clean)
        if torch:
            action = LinkAction("FLASHLIGHT", torch[1] or torch[2])
        else:
            query = None if parsed.intent is IntentType.RING_DEVICE else parsed.query
            action = LinkAction(parsed.intent.name, query, parsed.value)
        action.validate()
        actions.append(action)

    expand(text, 0)
    return tuple(actions)


def parse_actions(data: object) -> tuple[LinkAction, ...]:
    if not isinstance(data, list) or not 1 <= len(data) <= MAX_STEPS:
        raise ValueError("Invalid number of remote steps.")
    return tuple(LinkAction.parse(action) for action in data)


def compile_link_routine(
    command: str, parser: IntentParser, lookup: Callable[[str], str | None], aliases: list[str],
) -> list[tuple[str, tuple[LinkAction, ...]]] | None:
    routine = lookup(command)
    if routine is None:
        return None
    steps = split_link_steps(routine)
    if len(steps) <= 1:
        steps = parser.split_chained_commands(routine)
    targets = [extract_device_target(step, aliases) for step in steps]
    if not any(target for target, _ in targets):
        return None
    if not targets or len(targets) > MAX_STEPS or any(target is None for target, _ in targets):
        raise ValueError("Give every step in the linked routine a device name. Separate steps with 'then'.")
    return [(target, compile_remote_actions(text, parser, lookup)) for target, text in targets if target is not None]


def action_signature(actions: tuple[LinkAction, ...]) -> str:
    return hashlib.sha256(canonical_json([action.to_dict() for action in actions]).encode()).hexdigest()


def clipboard_action(text: str, *, use_link: bool = False) -> LinkAction:
    if use_link:
        text = extract_first_url(text) or ""
    action = LinkAction("LINK_PUSH" if use_link else "CLIPBOARD_PUSH", text)
    action.validate()
    return action


def extract_online_task(text: str, now: datetime) -> tuple[str, str, float] | None:
    request = _ONLINE_TASK.fullmatch(text.strip())
    if request is None:
        return None
    target, command = request.groups()
    deadline = now.timestamp() + 86_400
    if before := _BEFORE.fullmatch(command):
        clock, command = before.groups()
        if clock[0].isdigit():
            clock = f"at {clock}"
        deadline = parse_reminder_time(clock, now)
    command = re.sub(r",?\s+and\s+tell me when (?:it'?s done|it finishes)[.?!]?$", "", command, flags=re.I)
    return target.strip(), command, deadline


def encode_frame(kind: str, op_id: str, payload: dict) -> str:
    raw = canonical_json({"v": VERSION, "type": kind, "id": new_id(), "op_id": op_id, "ts": int(time.time()), "payload": payload})
    if len(raw) > FRAME_LIMIT:
        raise ValueError("Link message is too large.")
    return raw


def validate_envelope(raw: str | bytes, *, now: float | None = None) -> dict:
    frame = decode_json(raw)
    if set(frame) != {"v", "type", "id", "op_id", "ts", "payload"} or type(frame["v"]) is not int or frame["v"] != VERSION:
        raise ValueError("Invalid link frame version or fields.")
    if not isinstance(frame["type"], str) or frame["type"] not in _FRAME_TYPES or not isinstance(frame["payload"], dict):
        raise ValueError("Invalid link frame type.")
    stamp = frame["ts"]
    if type(stamp) is not int or abs(stamp - (time.time() if now is None else now)) > 30:
        raise ValueError("Expired link frame.")
    check_id(frame["id"])
    check_id(frame["op_id"])
    return frame
