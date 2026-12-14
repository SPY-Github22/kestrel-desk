import json

from src.core.android_bridge import AndroidBridge


class FakeKotlin:
    def __init__(self):
        self.actions = []

    def invoke(self, action, args, prepare):
        args = json.loads(args)
        self.actions.append((action, args, prepare))
        return json.dumps({
            "ok": True, "message": f"{action} result",
            "action_payload": {"id": "verified-target"} if prepare else None,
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
