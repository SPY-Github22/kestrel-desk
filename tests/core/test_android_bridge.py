import json

from src.core import android_bridge
from src.core.android_bridge import AndroidBridge


class FakeKotlin:
    def __init__(self):
        self.actions = []
        self.snapshot = {"scope": "browser:1", "app": "Chrome", "title": "Build report",
                         "lines": ["Build failed to resolve dependencies"], "controls": ["Retry"],
                         "qr": []}
        self.clipboard = "https://meet.google.com/abc-defg-hij"
        self.lobby = {"window": 3, "code": "abc-defg-hij", "mic": True, "camera": True}

    def invoke(self, action, args, prepare):
        args = json.loads(args)
        self.actions.append((action, args, prepare))
        payloads = {"DEVICE_ZONE": {"zone": "Asia/Kolkata"}, "SCREEN_SNAPSHOT": self.snapshot}
        if action == "CLIPBOARD_READ":
            assert not args["screen_fallback"]
            if self.clipboard is None:
                return json.dumps({"ok": False})
            payloads[action] = {"text": self.clipboard}
        if action.startswith("MEET_"):
            expected = args.get("target", {})
            if any(self.lobby.get(key) != expected[key] for key in ("window", "code") if key in expected):
                return json.dumps({"ok": False, "message": "Lobby changed"})
            if action == "MEET_MEDIA":
                self.lobby.update(mic=False, camera=False)
            if action == "MEET_JOIN":
                assert expected == self.lobby and not expected["mic"] and not expected["camera"]
            payloads[action] = self.lobby.copy()
        return json.dumps({
            "ok": True, "message": f"{action} result",
            "action_payload": {"id": "verified-target"} if prepare else payloads.get(action),
        })


def test_shared_android_dispatch_confirmation_runs_only_once_with_frozen_target(tmp_path):
    host = FakeKotlin()
    bridge = AndroidBridge(host, str(tmp_path))
    try:
        assert bridge.process_text("what all can you do for me")["status"] == "ok"
        assert bridge.process_text("set system volume to 30 percent")["status"] == "ok"
        assert host.actions[-1] == ("SYSTEM_VOLUME", {"query": "set", "value": 30, "source": "voice"}, False)
        request = bridge.process_text("turn Wi-Fi off")
        assert request["confirmation_required"]
        assert host.actions[-1][0] == "RADIO_CONTROL" and host.actions[-1][2]
        assert bridge.process_text("yes")["status"] == "ok"
        assert host.actions[-1][1]["target"] == {"id": "verified-target"}
        assert not host.actions[-1][2]
        size = len(host.actions)
        assert bridge.process_text("yes")["status"] == "error"
        assert len(host.actions) == size
        assert bridge.process_text("open ChatGPT in Chrome")["status"] == "ok"
        assert bridge.process_text("switch to tab two in Chrome")["status"] == "ok"
        assert host.actions[-1][1]["browser_tab"]["target"] == "two"
        assert bridge.process_text("what did I just say?")["message"].startswith("You said:")
        assert bridge.process_text("start taking notes")["status"] == "ok"
        assert bridge.process_text("stop taking notes")["status"] == "ok"
    finally:
        bridge.memory.close()


def test_android_reminders_share_time_rules_alarm_identity_and_choice(tmp_path):
    host = FakeKotlin()
    bridge = AndroidBridge(host, str(tmp_path))
    try:
        assert "9:00 AM IST" in bridge.process_text("remind me tomorrow at 9 am to call Mom")["message"]
        _, alarm, prepare = host.actions[-1]
        assert not prepare and alarm["id"] == 1 and alarm["due_ms"] > 0
        assert bridge.process_text("cancel my call reminder")["confirmation_required"]
        assert bridge.process_text("no")["ok"]
        assert bridge.process_text("remind me tomorrow at 5 pm to call Mom")["ok"]
        assert bridge.process_text("cancel reminder for call Mom")["clarification_required"]
        assert bridge.process_text("the 9 am one")["message"] == "Cancelled reminder 1 for call Mom."
        assert host.actions[-1] == ("REMINDER_ALARM_CANCEL", {"id": 1}, False)
        assert [entry.id for entry in bridge.memory.list_pending_reminders()] == [2]
    finally:
        bridge.memory.close()


def test_android_reboot_claims_recent_missed_reminders_once_and_restores_future_alarms(tmp_path, monkeypatch):
    bridge = AndroidBridge(FakeKotlin(), str(tmp_path))
    monkeypatch.setattr(android_bridge, "_bridge", bridge)
    now = 1_800_000_000
    monkeypatch.setattr(android_bridge.time, "time", lambda: now)
    try:
        bridge.memory.add_reminder("Too old", now - 172800, created_at=now - 180000)
        recent = bridge.memory.add_reminder("Just missed", now - 60, created_at=now - 120)
        future = bridge.memory.add_reminder("Still pending", now + 3600)
        restored = json.loads(android_bridge.reminder_event_json("boot"))
        assert [item["id"] for item in restored["due"]] == [recent.id]
        assert restored["pending"] == [{"id": future.id, "due_ms": (now + 3600) * 1000}]
        assert json.loads(android_bridge.reminder_event_json("alarm"))["due"] == []
    finally:
        bridge.memory.close()


def test_android_screen_summary_and_links_recheck_bound_visible_target(tmp_path):
    host = FakeKotlin()
    bridge = AndroidBridge(host, str(tmp_path))
    try:
        host.snapshot["lines"] += [f"Visible row {i}" for i in range(15)]
        assert bridge.process_text("what's on my screen")["clarification_required"]
        host.snapshot = {**host.snapshot, "lines": ["https://bit.ly/new"]}
        assert "Build failed" in bridge.process_text("errors")["message"]
        status = bridge.process_text("open the link on my screen")
        assert status["confirmation_required"] and "shortener" in status["message"]
        host.snapshot["lines"] = ["https://bit.ly/different"]
        assert not bridge.process_text("yes")["ok"]
        host.snapshot["qr"] = ["javascript:alert(1)"]
        assert "Unsafe" in bridge.process_text("scan QR code")["message"]
        assert not bridge.process_text("open the QR link")["ok"]
        assert not any(name == "OPEN_IN_CHROME" for name, _, _ in host.actions)
        host.snapshot["qr"] = ["https://www.google.com/"]
        assert bridge.process_text("scan QR code")["ok"]
        assert "google.com" in bridge.process_text("is that link safe?")["message"]
        assert bridge.process_text("open that link")["confirmation_required"]
        assert bridge.process_text("yes, go ahead")["ok"]
        assert host.actions[-1] == ("OPEN_IN_CHROME", {"query": "https://www.google.com/"}, False)
    finally:
        bridge.memory.close()


def test_android_bridge_notes_share_the_formatter_and_do_not_dispatch_discussion(tmp_path):
    host = FakeKotlin()
    bridge = AndroidBridge(host, str(tmp_path))
    try:
        assert bridge.start_notes().startswith("# Discussion Notes")
        result = bridge.capture_notes("We decided to open the application. Alexa, stop taking notes.")
        assert result == {"lines": ["- **Decision:** We decided to open the application."], "stop": True}
        assert "**Summary:** 1 pointers" in bridge.finish_notes(60)["footer"]
        assert host.actions == []
    finally:
        bridge.memory.close()


def test_android_meet_preloads_clipboard_and_joins_after_verified_media(tmp_path):
    host = FakeKotlin()
    bridge = AndroidBridge(host, str(tmp_path))
    try:
        command = "Open Google Meet, paste copied code and join after turning off mic and cam"
        host.clipboard = None
        assert not bridge.process_text(command)["ok"]
        assert [name for name, _, _ in host.actions] == ["CLIPBOARD_READ"]
        host.actions.clear()
        host.clipboard = "https://meet.google.com.evil.test/abc-defg-hij"
        assert not bridge.process_text(command)["ok"]
        assert [name for name, _, _ in host.actions] == ["CLIPBOARD_READ"]
        host.actions.clear()
        host.clipboard = "https://meet.google.com/abc-defg-hij"
        assert bridge.process_text(command)["ok"]
        assert [name for name, _, _ in host.actions] == [
            "CLIPBOARD_READ", "OPEN_IN_CHROME", "MEET_PASTE", "MEET_MEDIA", "MEET_PREVIEW", "MEET_JOIN",
        ]
        assert host.actions[2][1] == {"code": "abc-defg-hij"}
    finally:
        bridge.memory.close()


def test_android_meet_confirmations_freeze_lobby_and_muting_until_yes(tmp_path):
    host = FakeKotlin()
    bridge = AndroidBridge(host, str(tmp_path))
    try:
        response = bridge.process_text("join Google Meet")
        assert response["confirmation_required"]
        assert "mic and camera off" in response["message"]
        assert host.lobby["mic"]
        host.lobby["code"] = "new-code-abc"
        assert not bridge.process_text("yes")["ok"]
        assert host.lobby["mic"]
        assert bridge.process_text("join it")["confirmation_required"]
        assert bridge.process_text("yes")["ok"]
        assert host.actions[-1][0] == "MEET_JOIN"
    finally:
        bridge.memory.close()


def test_unverified_notes_keep_discussion_without_stopping(tmp_path, monkeypatch):
    bridge = AndroidBridge(FakeKotlin(), str(tmp_path))
    monkeypatch.setattr(android_bridge, "_bridge", bridge)
    try:
        android_bridge.notes_json("start")
        result = json.loads(android_bridge.notes_json(
            "append_untrusted", "We decided to open the application. Alexa, stop taking notes.",
        ))
        assert result == {"lines": ["- **Decision:** We decided to open the application."], "stop": False}
        assert not json.loads(android_bridge.notes_json("append_untrusted", "Alexa, stop overall."))["pause_voice"]
        assert json.loads(android_bridge.notes_json("append", "Alexa, stop overall."))["pause_voice"]
        assert not json.loads(android_bridge.notes_json("append", "I said Alexa stop overall in the test.")).get("pause_voice")
    finally:
        bridge.memory.close()


def test_android_bridge_supports_custom_wake_word(tmp_path, monkeypatch):
    host = FakeKotlin()
    android_bridge.initialize(host, str(tmp_path), "[]", "hey kestrel")
    try:
        res = android_bridge.process_text("hey kestrel, what time is it", "voice")
        assert res["ok"] is True
        android_bridge.set_wake_word("jarvis")
        res2 = android_bridge.process_text("hey jarvis, what time is it", "voice")
        assert res2["ok"] is True
    finally:
        android_bridge._get_bridge().memory.close()
        monkeypatch.setattr(android_bridge, "_bridge", None)
