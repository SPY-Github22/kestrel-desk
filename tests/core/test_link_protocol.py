from datetime import datetime, timezone

import pytest

from src.core.intent_parser import IntentParser, IntentType, extract_device_target
from src.core.link_protocol import (
    LinkAction, PairingInvitation, canonical_json, classify_remote_risk, compile_link_routine, compile_remote_actions,
    encode_frame, extract_online_task, new_id, validate_envelope,
)


@pytest.mark.parametrize(("text", "target", "command"), [
    ("on my phone, set a timer", "phone", "set a timer"),
    ("open Chrome on my laptop", "laptop", "open Chrome"),
    ("check my phone battery", "phone", "check battery"),
    ("lock my Gaming PC", "gaming pc", "lock screen"),
    ("ring my phone", "phone", "ring my phone"),
    ("remind me to charge my phone", None, "remind me to charge my phone"),
    ("type \"Open VS Code on my laptop\"", None, "type \"Open VS Code on my laptop\""),
    ("save a routine called work as open VS Code on my laptop", None, "save a routine called work as open VS Code on my laptop"),
    ("open https://example.com/on%20my%20laptop", None, "open https://example.com/on%20my%20laptop"),
    ("open VS Code on my Work Laptop", "work laptop", "open VS Code"),
])
def test_explicit_device_targets(text, target, command):
    assert extract_device_target(text, ["gaming PC", "work laptop"]) == (target, command)


def test_link_intents_and_typed_actions():
    parser = IntentParser()
    assert parser.parse("ring my phone").intent is IntentType.RING_DEVICE
    assert parser.parse("send what I copied to my laptop").intent is IntentType.SEND_CLIPBOARD
    assert parser.parse("is my phone connected").intent is IntentType.LINK_STATUS
    assert compile_remote_actions("turn on the flashlight", parser, lambda _: None) == (LinkAction("FLASHLIGHT", "on"),)


def test_pairing_uri_round_trip_with_ipv6_and_duplicate_rejected():
    invite = PairingInvitation("2001:db8::1", 8765, "a" * 64, "b" * 22)
    assert PairingInvitation.parse(invite.uri()) == invite
    with pytest.raises(ValueError):
        PairingInvitation.parse(invite.uri() + "&host=example.net")
    with pytest.raises(ValueError):
        PairingInvitation.parse("kestrel://pair?host=localhost&port=8765&pin=123456&cert_fp=" + "a" * 64)


def test_expired_and_malformed_application_frames():
    op_id = new_id()
    raw = encode_frame("exec", op_id, {"actions": [LinkAction("PLAY").to_dict()]})
    frame = validate_envelope(raw)
    assert frame["op_id"] == op_id
    with pytest.raises(ValueError, match="Expired"):
        validate_envelope(raw, now=frame["ts"] + 31)
    with pytest.raises(ValueError):
        validate_envelope(raw.replace('"v":1', '"v":1,"v":2'))
    with pytest.raises(ValueError):
        validate_envelope(canonical_json({**frame, "sender_id": new_id()}))


def test_routine_policy_runs_after_expansion():
    parser = IntentParser()
    routines = {"routine": "open VS Code and then drop speaker guard", "drop speaker guard": "listen to everyone again"}
    assert classify_remote_risk("RUN_IN_TERMINAL") == "forbidden"
    assert classify_remote_risk("LOCK_SCREEN") == "confirm"
    assert classify_remote_risk("BATTERY_STATUS") == "immediate"
    with pytest.raises(ValueError, match="unavailable"):
        compile_remote_actions("routine", parser, routines.get)
    with pytest.raises(ValueError):
        compile_remote_actions("run uname in terminal", parser, routines.get)
    assert compile_remote_actions("routine", parser, {"routine": "open VS Code and then check battery"}.get) == (
        LinkAction("OPEN_APP", "vs code"), LinkAction("BATTERY_STATUS"),
    )


def test_app_input_cannot_carry_flags_and_shared_url_must_be_safe():
    for invalid in (
        LinkAction("OPEN_APP", "pwsh.exe -Command whoami /"), LinkAction("LINK_PUSH", "javascript:alert(0)"),
        LinkAction("SET_VOLUME", value=True), LinkAction("RUN_IN_TERMINAL", "echo hello"),
    ):
        with pytest.raises(ValueError):
            invalid.validate()


def test_parse_offline_task_and_deadline():
    now = datetime(2026, 12, 25, 16, tzinfo=timezone.utc)
    parsed = extract_online_task("When my Work Laptop comes online, before 7 PM, open VS Code and tell me when it's done", now)
    assert parsed == ("Work Laptop", "open VS Code", datetime(2026, 12, 25, 19, tzinfo=timezone.utc).timestamp())


def test_named_routine_validates_all_actions_before_routing():
    parser = IntentParser()
    aliases = ["work laptop", "gaming PC"]
    routines = {"start work": "On my work laptop, open VS Code, then on my phone, set a timer for 25 minutes"}
    assert compile_link_routine("start work", parser, routines.get, aliases) == [
        ("work laptop", (LinkAction("OPEN_APP", "vs code"),)),
        ("phone", (LinkAction("TIMER_SET", value=1500),)),
    ]
    routines["start work"] += ", then on my gaming PC, run whoami in terminal"
    with pytest.raises(ValueError, match="unavailable"):
        compile_link_routine("start work", parser, routines.get, aliases)
