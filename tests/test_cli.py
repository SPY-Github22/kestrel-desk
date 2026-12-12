"""Unit tests for the Mini Alexa Terminal CLI (src.cli)."""

import json
from unittest.mock import MagicMock, patch

import pytest

from src.cli import execute_direct_fallback, format_command, main, send_ipc_command
from src.core.intent_parser import IntentType, ParsedIntent
from src.vision.screen_locator import TargetLocation
from src.media.spotify_controller import TrackInfo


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
        assert res_click["status"] == "ok"
        assert "daemon" in res_click["message"].lower()


def test_main_cli_help(capsys):
    ret = main(["--help"])
    assert ret == 0
    captured = capsys.readouterr().out
    assert "Alexa Spotify Terminal Controller" in captured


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
        assert res_hw["status"] == "ok"
        assert res_hw["intent"] == "UNSUPPORTED_HARDWARE"

        with patch("src.desktop.system_controller.SystemController.open_app_instances", return_value=(True, "Opened 2 instances of terminal.")):
            res_apps = execute_direct_fallback("open 2 terminals")
            assert res_apps["status"] == "ok"
            assert res_apps["intent"] == "OPEN_APP"
            assert "2 instances" in res_apps["message"]

        res_run = execute_direct_fallback("run ls -la in terminal")
        assert res_run["status"] == "ok"
        assert res_run["intent"] == "RUN_IN_TERMINAL"
        assert "daemon" in res_run["message"].lower()

        res_hist = execute_direct_fallback("what did i say previously")
        assert res_hist["status"] == "ok"
        assert res_hist["intent"] == "RECALL_HISTORY"
        assert "daemon" in res_hist["message"].lower()

        res_stop = execute_direct_fallback("turn off")
        assert res_stop["status"] == "ok"
        assert res_stop["intent"] == "STOP_LISTENING"
        assert "daemon" in res_stop["message"].lower()

        mock_spotify.ensure_running.assert_not_called()
