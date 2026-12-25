"""Unit tests for the Mini Alexa Terminal CLI (src.cli)."""

import json
from unittest.mock import MagicMock, patch

import pytest

from src.cli import execute_direct_fallback, format_command, main, send_ipc_command
from src.core.intent_parser import IntentType, ParsedIntent
from src.vision.screen_locator import TargetLocation
from src.media.spotify_controller import TrackInfo


@pytest.fixture(autouse=True)
def isolated_memory(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))


def test_format_command_mappings():
    # Play commands
    assert format_command(["play", "muskaane", "jhoothi", "hain"]) == "play muskaane jhoothi hain"
    assert format_command(["p", "starboy"]) == "play starboy"
    assert format_command(["play"]) == "resume"

    # Playback controls
    assert format_command(["pause"]) == "pause"
    assert format_command(["stop"]) == "pause"
    assert format_command(["resume"]) == "resume"
    assert format_command(["unpause"]) == "resume"
    assert format_command(["next"]) == "next"
    assert format_command(["skip"]) == "next"
    assert format_command(["n"]) == "next"
    assert format_command(["prev"]) == "previous"
    assert format_command(["previous"]) == "previous"
    assert format_command(["back"]) == "previous"

    # Status / Info
    assert format_command(["current"]) == "what song are you playing"
    assert format_command(["status"]) == "what song are you playing"
    assert format_command(["song"]) == "what song are you playing"

    # Volume controls
    assert format_command(["vol", "80"]) == "set volume to 80 percent"
    assert format_command(["volume", "50"]) == "set volume to 50 percent"
    assert format_command(["vol", "+10"]) == "volume up by 10"
    assert format_command(["vol", "-15"]) == "volume down by 15"
    assert format_command(["vol", "up"]) == "volume up"
    assert format_command(["vol", "down"]) == "volume down"

    # Artist and Playlist
    assert format_command(["artist", "arijit", "singh"]) == "play songs by arijit singh"
    assert format_command(["playlist", "bollywood", "top", "50"]) == "play playlist bollywood top 50"
    assert format_command(["random"]) == "play some music"
    assert format_command(["random", "hindi"]) == "play some hindi music"
    assert format_command(["notepad"]) == "open notepad"
    assert format_command(["kwrite"]) == "open notepad"
    assert format_command(["type", "hello", "world"]) == "type hello world"
    assert format_command(["find", "close", "notepad"]) == "find close notepad"
    assert format_command(["where", "to", "click", "to", "close", "notepad"]) == "where to click to close notepad"
    assert format_command(["brightness", "60"]) == "set brightness to 60"
    assert format_command(["timer", "5", "minutes"]) == "timer for 5 minutes"
    assert format_command(["battery"]) == "check battery"
    assert format_command(["screenshot"]) == "take a screenshot"

    # Direct song / raw utterance
    assert format_command(["kesariya"]) == "kesariya"
    assert format_command(["koi", "gaana", "bajo", "do"]) == "koi gaana bajo do"
    assert format_command([]) == ""


def test_send_ipc_command_success():
    mock_socket = MagicMock()
    mock_file = MagicMock()

    # Simulate server broadcasting initial state, notification, then returning execution result
    mock_file.readline.side_effect = [
        json.dumps({"state": "IDLE", "text": ""}) + "\n",
        json.dumps({"state": "RESPONDING", "text": "Playing Muskaane Jhoothi Hai"}) + "\n",
        json.dumps({"status": "ok", "message": "Playing Muskaane Jhoothi Hai", "intent": "SEARCH_AND_PLAY"}) + "\n",
    ]
    mock_socket.__enter__.return_value = mock_socket
    mock_file.__enter__.return_value = mock_file
    mock_socket.makefile.return_value = mock_file

    with patch("src.cli.get_ipc_socket_path") as mock_path, patch("socket.socket", return_value=mock_socket):
        mock_path.return_value.exists.return_value = True

        res = send_ipc_command("play muskaane jhoothi hain")
        assert res is not None
        assert res["status"] == "ok"
        assert res["message"] == "Playing Muskaane Jhoothi Hai"
        assert res["intent"] == "SEARCH_AND_PLAY"


def test_send_ipc_command_offline():
    with patch("src.cli.get_ipc_socket_path") as mock_path:
        mock_path.return_value.exists.return_value = False
        assert send_ipc_command("play starboy") is None


def test_execute_direct_fallback():
    mock_spotify = MagicMock()
    mock_spotify.ensure_running.return_value = True
    mock_spotify.search_and_play.return_value = True
    mock_spotify.get_current_track.return_value = TrackInfo(
        title="Starboy",
        artist="The Weeknd",
        album="Starboy",
        uri="spotify:track:123",
        track_id="123",
    )

    with patch("src.media.spotify_controller.SpotifyController", return_value=mock_spotify):
        res = execute_direct_fallback("play starboy")
        assert res["status"] == "ok"
        assert "Playing starboy" in res["message"]
        assert res["track"]["title"] == "Starboy"
        mock_spotify.search_and_play.assert_called_with("starboy")

        res_how = execute_direct_fallback("how are you")
        assert res_how["status"] == "ok"
        assert res_how["intent"] == "HOW_ARE_YOU"
        assert len(res_how["message"]) > 0

        with patch("src.desktop.desktop_controller.DesktopController.launch_notepad", return_value=True), \
             patch("src.desktop.desktop_controller.DesktopController.type_text", return_value=True):
            res_np = execute_direct_fallback("open notepad")
            assert res_np["intent"] == "OPEN_NOTEPAD"
            assert res_np["status"] == "ok"

            res_type = execute_direct_fallback("type quick test")
            assert res_type["intent"] == "TYPE_TEXT"
            assert res_type["status"] == "ok"

        fake_loc = TargetLocation(
            x=1200,
            y=54,
            description="Notepad: Close button",
            target_app="Notepad",
            action="close",
            found=True,
            speech="Here is where you click to close Notepad.",
        )
        with patch("src.vision.screen_locator.ScreenLocator.locate", return_value=fake_loc):
            res_find = execute_direct_fallback("where to click to close notepad")
            assert res_find["status"] == "ok"
            assert res_find["intent"] == "FIND_ON_SCREEN"
            assert "(1200, 54)" in res_find["message"]

        with patch("src.desktop.system_controller.SystemController.set_brightness_percent", return_value=(True, "Brightness set to 60 percent.")):
            res_br = execute_direct_fallback("set brightness to 60")
            assert res_br["status"] == "ok"
            assert res_br["intent"] == "BRIGHTNESS_SET"
            assert "60 percent" in res_br["message"]

        res_click = execute_direct_fallback("click ChatGPT")
        assert res_click["status"] == "error"
        assert "daemon" in res_click["message"].lower()


def test_main_cli_help(capsys):
    ret = main(["--help"])
    assert ret == 0
    captured = capsys.readouterr().out
    assert "Kestrel Desk Terminal Controller" in captured


def test_main_cli_ipc_execution(capsys):
    fake_response = {
        "status": "ok",
        "message": "Playing Muskaane Jhoothi Hai",
        "track": {
            "title": "Muskaane Jhoothi Hai",
            "artist": "Suman Sridhar",
            "album": "Talaash",
        },
    }
    with patch("src.cli.send_ipc_command", return_value=fake_response):
        ret = main(["play", "muskaane", "jhoothi", "hain"])
        assert ret == 0
        captured = capsys.readouterr().out
        assert "Playing Muskaane Jhoothi Hai" in captured
        assert "Muskaane Jhoothi Hai" in captured
        assert "Suman Sridhar" in captured


def test_execute_direct_fallback_unknown_does_not_launch_spotify():
    mock_spotify = MagicMock()
    with patch("src.media.spotify_controller.SpotifyController", return_value=mock_spotify):
        res = execute_direct_fallback("xyzzy blorf quux")
        assert res["status"] == "error"
        assert res["intent"] == "UNKNOWN"
        assert "not recognized" in res["message"].lower()
        mock_spotify.ensure_running.assert_not_called()
        mock_spotify.search_and_play.assert_not_called()


def test_execute_direct_fallback_new_intents():
    mock_spotify = MagicMock()
    with patch("src.media.spotify_controller.SpotifyController", return_value=mock_spotify):
        with patch("src.desktop.system_telemetry.format_system_status_summary", return_value="CPU 12%, RAM 45%, disk 70%."):
            res_sys = execute_direct_fallback("system status")
            assert res_sys["status"] == "ok"
            assert res_sys["intent"] == "SYSTEM_STATUS"
            assert "CPU 12%" in res_sys["message"]

        with patch("src.desktop.web_search.WebSearchClient.answer_query", return_value=(True, "Water boils at 100 C.")):
            res_web = execute_direct_fallback("search online for boiling point of water")
            assert res_web["status"] == "ok"
            assert res_web["intent"] == "WEB_SEARCH"
            assert "100 C" in res_web["message"]

        with patch("src.desktop.system_controller.SystemController.set_power_profile", return_value=(True, "Switched power profile to performance.")):
            res_pwr = execute_direct_fallback("performance mode")
            assert res_pwr["status"] == "ok"
            assert res_pwr["intent"] == "POWER_PROFILE"
            assert "performance" in res_pwr["message"]

        res_hw = execute_direct_fallback("increase fan speed")
        assert res_hw["status"] == "error"
        assert res_hw["intent"] == "UNSUPPORTED_HARDWARE"

        with patch("src.desktop.system_controller.SystemController.open_app_instances", return_value=(True, "Opened 2 instances of terminal.", [])):
            res_apps = execute_direct_fallback("open 2 terminals")
            assert res_apps["status"] == "ok"
            assert res_apps["intent"] == "OPEN_APP"
            assert "2 instances" in res_apps["message"]

        res_run = execute_direct_fallback("run ls -la in terminal")
        assert res_run["status"] == "error"
        assert res_run["intent"] == "RUN_IN_TERMINAL"
        assert "daemon" in res_run["message"].lower()

        res_hist = execute_direct_fallback("what did i say previously")
        assert res_hist["status"] == "error"
        assert res_hist["intent"] == "RECALL_HISTORY"
        assert "daemon" in res_hist["message"].lower()

        res_stop = execute_direct_fallback("turn off")
        assert res_stop["status"] == "error"
        assert res_stop["intent"] == "STOP_LISTENING"
        assert "daemon" in res_stop["message"].lower()

        mock_spotify.ensure_running.assert_not_called()


def test_ipc_timeout_never_replays_a_sent_command(capsys):
    mock_socket = MagicMock()
    mock_socket.__enter__.return_value = mock_socket
    responses = mock_socket.makefile.return_value.__enter__.return_value
    responses.readline.side_effect = TimeoutError
    with patch("src.cli.get_ipc_socket_path"), patch("socket.socket", return_value=mock_socket):
        with patch("src.cli.execute_direct_fallback") as fallback:
            assert main(["open", "firefox"]) == 1
            fallback.assert_not_called()
    assert "command may have run" in capsys.readouterr().err


def test_offline_routines_round_trip_and_stop_on_failed_step():
    command = "remember quiet work means system status then performance mode"
    assert execute_direct_fallback(command)["status"] == "ok"
    assert "quiet work" in execute_direct_fallback("list routines")["message"]
    with patch("src.desktop.system_telemetry.format_system_status_summary", return_value="Ready"), \
         patch("src.desktop.system_controller.SystemController.set_power_profile", return_value=(False, "Unavailable")), \
         patch("src.desktop.system_controller.SystemController.open_app") as open_app:
        result = execute_direct_fallback("run quiet work")
        assert result["message"] == "Unavailable"
        assert result["status"] == "error"
        result = execute_direct_fallback("performance mode then open firefox")
        assert result["status"] == "error"
        open_app.assert_not_called()
    assert execute_direct_fallback("forget routine quiet work")["status"] == "ok"
    assert execute_direct_fallback("forget routine quiet work")["status"] == "error"


def test_offline_split_reports_actual_controller_result():
    with patch("src.desktop.system_controller.SystemController.split_windows_half", return_value=(False, "No windows")) as split:
        result = execute_direct_fallback("put two terminals on the left 50/50")
    split.assert_called_once_with("left", "terminal")
    assert (result["status"], result["message"]) == ("error", "No windows")


def test_offline_audio_and_radio_dispatch():
    with patch("src.desktop.system_controller.SystemController") as system, \
         patch("src.media.spotify_controller.SpotifyController") as spotify:
        ctrl = system.return_value
        ctrl.system_volume.return_value = (True, "System volume is 0 percent.")
        ctrl.microphone_mute.return_value = (True, "The microphone is unmuted.")
        ctrl.radio_power.return_value = (False, "Wi-Fi is off.")
        assert execute_direct_fallback("set system volume to 0")["status"] == "ok"
        ctrl.system_volume.assert_called_once_with("set", 0)
        assert execute_direct_fallback("unmute mic")["status"] == "ok"
        ctrl.microphone_mute.assert_called_once_with("unmute")
        assert execute_direct_fallback("wifi status")["status"] == "ok"
        assert execute_direct_fallback("enable wifi")["status"] == "error"
        ctrl.set_radio_power.assert_not_called()
        spotify.assert_not_called()


def test_offline_clipboard_and_chrome_dispatch():
    with patch("src.desktop.desktop_controller.DesktopController.read_clipboard_text", return_value=(True, "sky colors")), \
         patch("src.desktop.web_search.WebSearchClient.answer_clipboard_query", return_value=(True, "Blue light scatters.")) as lookup, \
         patch("src.desktop.system_controller.SystemController.open_in_chrome", return_value=(True, "Opening Chrome.")) as chrome:
        assert execute_direct_fallback("read what I copied")["message"] == "sky colors"
        assert execute_direct_fallback("look up what I copied")["message"] == "Blue light scatters."
        lookup.assert_called_once_with("sky colors")
        assert execute_direct_fallback("open example.com/Case in chrome")["status"] == "ok"
        chrome.assert_called_once_with("example.com/Case")


@pytest.mark.parametrize("phrase", ["connect wifi to Home", "connect bluetooth Pixel Buds"])
def test_offline_cli_cannot_apply_named_connections(phrase):
    with patch("src.desktop.system_controller.SystemController") as controller:
        result = execute_direct_fallback(phrase)
    assert result["status"] == "error"
    assert "confirmation" in result["message"]
    controller.assert_not_called()


def test_cli_prints_exact_confirmation_command(capsys):
    response = {"status": "ok", "message": "Confirm closing the Chrome tab YouTube?", "confirmation_required": True}
    with patch("src.cli.send_ipc_command", return_value=response):
        assert main(["close", "the", "YouTube", "tab", "in", "Chrome"]) == 0
    assert "Run `kestrel yes` to confirm" in capsys.readouterr().out


def test_offline_browser_guidance_allowed_but_close_requires_daemon():
    from src.desktop.browser_controller import BrowserResult
    with patch("src.desktop.browser_controller.BrowserTabController") as browser:
        browser.return_value.execute.return_value = BrowserResult(True, "Found the tab close control.")
        assert execute_direct_fallback("where can i close my current chrome tab")["status"] == "ok"
        assert browser.return_value.execute.call_args.args[0].guide
        browser.reset_mock()
        assert execute_direct_fallback("close my current Chrome tab")["status"] == "error"
        browser.assert_not_called()


def test_offline_help_capabilities_does_not_launch_spotify():
    with patch("src.media.spotify_controller.SpotifyController") as spotify:
        result = execute_direct_fallback("what all can you do for me")
    assert result["status"] == "ok"
    assert result["intent"] == "HELP"
    assert "Spotify" in result["message"]
    assert "Chrome" in result["message"]
    spotify.assert_not_called()
