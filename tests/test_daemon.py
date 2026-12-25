"""Unit and integration tests for MiniAlexaDaemon."""

import subprocess
import time
from unittest.mock import MagicMock, call, patch
from datetime import datetime, timezone

import pytest
from PyQt6.QtWidgets import QApplication
from src.ui.circle_widget import CircleState
from src.daemon import MiniAlexaDaemon
from src.core.intent_parser import IntentParser, SASSY_HOW_ARE_YOU_EN, SASSY_HOW_ARE_YOU_HI
from src.core.memory_store import MemoryStore
from src.vision.screen_locator import TargetLocation, WindowInfo
from src.vision.browser_tabs import BrowserTab, BrowserTabStrip, ChromePage, PageControl, TabControl
from src.vision.screen_reader import ScreenSnapshot
from src.voice.song_recognizer import RecognizedSong
from src.voice.speaker_verifier import SpeakerVerificationError
from src.voice.voice_engine import VoiceState
from src.media.spotify_controller import TrackInfo


@pytest.fixture(scope="session")
def qapp():
    """Create a headless offscreen QApplication instance for testing."""
    app = QApplication.instance()
    if app is None:
        app = QApplication(["pytest", "-platform", "offscreen"])
    return app


@pytest.fixture(autouse=True)
def isolated_ipc(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))


@pytest.fixture
def mock_components(qapp):
    mock_spotify = MagicMock()
    mock_spotify.get_volume.return_value = (0.75, False)
    mock_spotify.get_current_track.return_value = TrackInfo(
        title="Bohemian Rhapsody",
        artist="Queen",
        album="A Night at the Opera",
        uri="spotify:track:123",
        track_id="123",
    )

    mock_tts = MagicMock()
    mock_widget = MagicMock()
    mock_widget.x.return_value = 830
    mock_widget.y.return_value = 40
    mock_widget.circle.x.return_value = 97
    mock_widget.circle.y.return_value = 4
    mock_widget.circle.width.return_value = 66
    mock_widget.circle.height.return_value = 66
    mock_desktop = MagicMock()
    mock_locator = MagicMock()
    mock_overlay = MagicMock()
    mock_system = MagicMock()
    mock_system.open_app.return_value = (True, "Opening Firefox.")
    mock_system.window_action.return_value = (True, "Minimized Firefox.")
    mock_system.adjust_brightness.return_value = (True, "Brightness set to 35 percent.")
    mock_system.get_battery_status.return_value = (True, "Battery is at 80 percent.")
    mock_system.get_time_summary.return_value = "It's 9:00 PM on Tuesday, December 8."
    mock_system.wait_for_window.return_value = (True, MagicMock())
    mock_system.set_power_profile.return_value = (True, "Power profile set to performance.")
    mock_system.open_app_instances.return_value = (True, "Opening 2 terminal windows.", [])
    mock_system.split_windows_half.return_value = (True, "Tiled 2 Terminal windows 50/50 on the left side.")
    mock_web = MagicMock()
    mock_web.answer_query.return_value = (True, "Gallium melts at 29.76 degrees Celsius.")

    daemon = MiniAlexaDaemon(
        spotify_controller=mock_spotify,
        desktop_controller=mock_desktop,
        screen_locator=mock_locator,
        pointer_overlay=mock_overlay,
        system_controller=mock_system,
        memory_store=MemoryStore(db_path=":memory:"),
        web_search=mock_web,
        intent_parser=IntentParser(),
        tts=mock_tts,
        widget=mock_widget,
        model_path="/nonexistent/model",
        enable_tts=True,
    )
    try:
        yield daemon, mock_spotify, mock_tts, mock_widget
    finally:
        daemon.stop()


def test_daemon_wake_and_timeout(mock_components):
    daemon, _, _, mock_widget = mock_components

    daemon.on_wake_detected()
    mock_widget.update_state.assert_called_with(CircleState.LISTENING)

    daemon.on_listening_timeout()
    mock_widget.update_state.assert_called_with(CircleState.IDLE)


def test_daemon_command_search_and_play(mock_components):
    daemon, mock_spotify, mock_tts, mock_widget = mock_components

    daemon.process_command("play bohemian rhapsody")

    mock_spotify.search_and_play.assert_called_once_with("bohemian rhapsody")
    mock_widget.show_status.assert_called_with("Playing bohemian rhapsody", state=CircleState.RESPONDING, duration_sec=4.0)
    mock_tts.speak.assert_called_with("Playing bohemian rhapsody", non_blocking=True)


def test_daemon_command_play_artist(mock_components):
    daemon, mock_spotify, mock_tts, mock_widget = mock_components

    daemon.process_command("play songs of eminem")

    mock_spotify.play_artist.assert_called_once_with("eminem")
    mock_widget.show_status.assert_called_with("Playing songs by Eminem", state=CircleState.RESPONDING, duration_sec=4.0)
    mock_tts.speak.assert_called_with("Playing songs by Eminem", non_blocking=True)


def test_daemon_command_play_playlist(mock_components):
    daemon, mock_spotify, mock_tts, mock_widget = mock_components

    daemon.process_command("play the playlist of arijit singh")

    mock_spotify.search_and_play_playlist.assert_called_once_with("arijit singh")
    mock_widget.show_status.assert_called_with(
        "Playing playlist arijit singh", state=CircleState.RESPONDING, duration_sec=4.0
    )
    mock_tts.speak.assert_called_with("Playing playlist arijit singh", non_blocking=True)


def test_daemon_command_play_random_personal_playlist(mock_components):
    daemon, mock_spotify, mock_tts, mock_widget = mock_components
    mock_spotify.play_random_personal_playlist.return_value = (True, "Chill")

    daemon.process_command("play some music from any of my playlists")

    mock_spotify.play_random_personal_playlist.assert_called_once()
    mock_widget.show_status.assert_called_with(
        "Playing your Chill playlist", state=CircleState.RESPONDING, duration_sec=4.0
    )
    mock_tts.speak.assert_called_with("Playing your Chill playlist", non_blocking=True)


def test_daemon_command_play_random_music(mock_components):
    daemon, mock_spotify, mock_tts, mock_widget = mock_components

    # Random music in Hindi
    mock_spotify.play_random_music.return_value = ("Bollywood Top 50", "Hindi")
    daemon.process_command("kuch gaane bajao")
    mock_spotify.play_random_music.assert_called_with(language="hindi")
    mock_tts.speak.assert_called_with("Playing Bollywood Top 50", non_blocking=True)

    # Random music in English
    mock_spotify.play_random_music.return_value = ("Today's Top Hits", "English")
    daemon.process_command("play some english songs")
    mock_spotify.play_random_music.assert_called_with(language="english")
    mock_tts.speak.assert_called_with("Playing Today's Top Hits", non_blocking=True)

    # Random music auto
    mock_spotify.play_random_music.return_value = ("Global Top 50", "English")
    daemon.process_command("play some music")
    mock_spotify.play_random_music.assert_called_with(language="auto")
    mock_tts.speak.assert_called_with("Playing Global Top 50", non_blocking=True)


def test_daemon_command_play_something_else(mock_components):
    daemon, mock_spotify, mock_tts, mock_widget = mock_components
    mock_spotify.play_something_else.return_value = (True, "Playing your Chill playlist")

    daemon.process_command("play something else")
    mock_spotify.play_something_else.assert_called_once()
    mock_tts.speak.assert_called_with("Playing your Chill playlist", non_blocking=True)
    mock_widget.show_status.assert_called_with(
        "Playing your Chill playlist", state=CircleState.RESPONDING, duration_sec=4.0
    )


def test_daemon_command_playback_controls(mock_components):
    daemon, mock_spotify, mock_tts, mock_widget = mock_components

    # Play / Resume
    daemon.process_command("resume")
    mock_spotify.play.assert_called_once()
    mock_tts.speak.assert_called_with("Resuming Spotify", non_blocking=True)

    # Pause
    daemon.process_command("pause")
    mock_spotify.pause.assert_called_once()
    mock_tts.speak.assert_called_with("Paused", non_blocking=True)

    # Next
    daemon.process_command("next song")
    mock_spotify.next.assert_called_once()
    mock_tts.speak.assert_called_with("Next track", non_blocking=True)

    # Previous
    daemon.process_command("previous song")
    mock_spotify.previous.assert_called_once()
    mock_tts.speak.assert_called_with("Previous track", non_blocking=True)

    # Next Video
    daemon.process_command("next video")
    mock_spotify.video_next.assert_called_once()
    mock_tts.speak.assert_called_with("Next video", non_blocking=True)

    # Previous Video
    daemon.process_command("previous video")
    mock_spotify.video_previous.assert_called_once()
    mock_tts.speak.assert_called_with("Previous video", non_blocking=True)

    # Next Playlist
    mock_spotify.play_next_playlist.return_value = "Workout"
    daemon.process_command("next playlist")
    mock_spotify.play_next_playlist.assert_called_once()
    mock_tts.speak.assert_called_with("Playing Workout", non_blocking=True)

    # Previous Playlist
    mock_spotify.play_previous_playlist.return_value = "Chill"
    daemon.process_command("previous playlist")
    mock_spotify.play_previous_playlist.assert_called_once()
    mock_tts.speak.assert_called_with("Playing Chill", non_blocking=True)


def test_daemon_command_volume_controls(mock_components):
    daemon, mock_spotify, mock_tts, mock_widget = mock_components

    # Volume up
    daemon.process_command("volume up by 10")
    mock_spotify.volume_up.assert_called_with(10)
    mock_tts.speak.assert_called_with("Volume 75 percent", non_blocking=True)

    # Volume down
    daemon.process_command("volume down")
    mock_spotify.volume_down.assert_called_with(10)

    # Set volume
    daemon.process_command("set volume to 60 percent")
    mock_spotify.set_volume.assert_called_with(60)
    mock_tts.speak.assert_called_with("Volume 60 percent", non_blocking=True)

    # Mute
    daemon.process_command("mute")
    mock_spotify.set_mute.assert_called_with(True)
    mock_tts.speak.assert_called_with("Muted", non_blocking=True)

    # Unmute
    daemon.process_command("unmute")
    mock_spotify.set_mute.assert_called_with(False)
    mock_tts.speak.assert_called_with("Unmuted", non_blocking=True)


def test_daemon_resumes_playback_after_volume_command(mock_components):
    daemon, mock_spotify, mock_tts, mock_widget = mock_components

    # Simulate music ducking on wake
    daemon._was_playing_before_wake = True
    daemon.process_command("volume up by 10")

    mock_spotify.volume_up.assert_called_with(10)
    mock_spotify.play.assert_called_once()
    assert daemon._was_playing_before_wake is False

    # Verify pause does not resume playback
    mock_spotify.play.reset_mock()
    daemon._was_playing_before_wake = True
    daemon.process_command("pause")
    mock_spotify.pause.assert_called_once()
    mock_spotify.play.assert_not_called()
    assert daemon._was_playing_before_wake is False


def test_daemon_command_what_is_playing(mock_components):
    daemon, mock_spotify, mock_tts, mock_widget = mock_components

    daemon.process_command("what is playing")
    mock_spotify.get_current_track.assert_called_once()
    mock_tts.speak.assert_called_with("Now playing Bohemian Rhapsody by Queen", non_blocking=True)
    mock_widget.show_status.assert_called_with(
        "Now playing Bohemian Rhapsody by Queen", state=CircleState.RESPONDING, duration_sec=4.0
    )


def test_daemon_command_unknown(mock_components):
    daemon, mock_spotify, mock_tts, mock_widget = mock_components

    daemon.process_command("")
    mock_tts.speak.assert_called_with("Sorry, I didn't catch that", non_blocking=True)
    mock_widget.show_status.assert_called_with("Sorry, I didn't catch that", state=CircleState.IDLE, duration_sec=4.0)


def test_daemon_lockscreen_transition():
    mock_widget = MagicMock()
    mock_monitor = MagicMock()
    mock_monitor.is_locked = False

    daemon = MiniAlexaDaemon(
        widget=mock_widget,
        lockscreen_monitor=mock_monitor,
        model_path="/nonexistent/model",
    )

    daemon._on_lock_state_changed(True)
    daemon._on_lock_state_changed(False)
    assert mock_widget.set_locked.call_args_list == [call(False), call(True), call(False)]


def test_daemon_wake_word_toggle():
    mock_tray = MagicMock()
    daemon = MiniAlexaDaemon(
        tray_icon=mock_tray,
        model_path="/nonexistent/model",
    )

    daemon.set_wake_word_enabled(False)
    assert daemon.voice_engine.is_wake_word_enabled is False
    mock_tray.set_wake_word_enabled.assert_called_with(False)

    daemon.set_wake_word_enabled(True)
    assert daemon.voice_engine.is_wake_word_enabled is True
    mock_tray.set_wake_word_enabled.assert_called_with(True)


def test_mute_quickshell_audio(mock_components):
    daemon, _, _, _ = mock_components

    sample_sink_inputs = """
Sink Input #12
\tDriver: PipeWire
\tapplication.name = "Spotify"
\tmedia.name = "Audio Stream"

Sink Input #34
\tDriver: PipeWire
\tapplication.name = "quickshell"
\tmedia.name = "Ambient Audio"
"""
    with patch("subprocess.check_output", return_value=sample_sink_inputs) as mock_pactl, \
         patch("subprocess.run") as mock_run:
        daemon._mute_quickshell_audio(True)
        mock_pactl.assert_called_with(["pactl", "list", "sink-inputs"], text=True, stderr=subprocess.DEVNULL)
        mock_run.assert_called_with(
            ["pactl", "set-sink-input-mute", "34", "1"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        mock_run.reset_mock()
        daemon._mute_quickshell_audio(False)
        mock_run.assert_called_with(
            ["pactl", "set-sink-input-mute", "34", "0"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


def test_lock_state_changed_mutes_quickshell_if_playing(mock_components):
    daemon, mock_spotify, _, _ = mock_components
    mock_spotify.is_running.return_value = True
    mock_spotify.get_playback_status.return_value = "Playing"

    with patch.object(daemon, "_mute_quickshell_audio") as mock_mute:
        daemon._on_lock_state_changed(True)
        mock_mute.assert_called_with(True)


def test_daemon_command_recognize_song_success(mock_components):
    daemon, mock_spotify, mock_tts, mock_widget = mock_components

    matched_song = RecognizedSong(title="Espresso", artist="Sabrina Carpenter")
    with patch.object(daemon.recognizer, "recognize", return_value=matched_song):
        daemon.process_command("recognize this song")

        mock_spotify.search_and_play.assert_called_with("Espresso Sabrina Carpenter")
        mock_tts.speak.assert_any_call("I'm listening, go ahead.", non_blocking=False)
        mock_tts.speak.assert_any_call("Found Espresso by Sabrina Carpenter. Playing now.", non_blocking=True)
        mock_widget.show_status.assert_called_with(
            "Found Espresso by Sabrina Carpenter. Playing now.",
            state=CircleState.RESPONDING,
            duration_sec=4.0,
        )


def test_daemon_command_recognize_song_no_match(mock_components):
    daemon, mock_spotify, mock_tts, mock_widget = mock_components

    with patch.object(daemon.recognizer, "recognize", return_value=None):
        daemon.process_command("recognize this song")

        mock_spotify.search_and_play.assert_not_called()
        mock_tts.speak.assert_any_call("I'm listening, go ahead.", non_blocking=False)
        mock_tts.speak.assert_any_call("Sorry, I couldn't recognize that song", non_blocking=True)
        mock_widget.show_status.assert_called_with(
            "Sorry, I couldn't recognize that song",
            state=CircleState.IDLE,
            duration_sec=4.0,
        )


def test_daemon_execute_terminal_command(mock_components):
    daemon, mock_spotify, mock_tts, mock_widget = mock_components

    # Test play command via terminal
    res_play = daemon.execute_terminal_command("play muskaane jhoothi hain")
    assert res_play["status"] == "ok"
    assert res_play["intent"] == "SEARCH_AND_PLAY"
    mock_spotify.search_and_play.assert_called_with("muskaane jhoothi hain")

    # Test pause command via terminal
    res_pause = daemon.execute_terminal_command("pause")
    assert res_pause["status"] == "ok"
    assert res_pause["intent"] == "PAUSE"
    mock_spotify.pause.assert_called_once()

    # Test status / what is playing via terminal
    res_status = daemon.execute_terminal_command("what is playing")
    assert res_status["status"] == "ok"
    assert res_status["intent"] == "WHAT_IS_PLAYING"
    assert res_status["track"]["title"] == "Bohemian Rhapsody"

    # Test tell shut up command via terminal
    res_shut_up = daemon.execute_terminal_command("tell pragnay to shut up")
    assert res_shut_up["status"] == "ok"
    assert res_shut_up["intent"] == "TELL_SHUT_UP"
    assert res_shut_up["message"] == "Shut up Pragnay"
    mock_tts.speak.assert_called_with("Shut up Pragnay", non_blocking=True)

    # Test how are you command via terminal
    res_how_are_you = daemon.execute_terminal_command("alexa how are you")
    assert res_how_are_you["status"] == "ok"
    assert res_how_are_you["intent"] == "HOW_ARE_YOU"
    assert res_how_are_you["message"] in SASSY_HOW_ARE_YOU_EN
    mock_tts.speak.assert_called_with(res_how_are_you["message"], non_blocking=True)

    # Test open notepad via terminal
    res_notepad = daemon.execute_terminal_command("open notepad")
    assert res_notepad["status"] == "ok"
    assert res_notepad["intent"] == "OPEN_NOTEPAD"
    daemon.desktop.launch_notepad.assert_called_once()

    # Test type text via terminal
    res_type = daemon.execute_terminal_command("type hello world")
    assert res_type["status"] == "ok"
    assert res_type["intent"] == "TYPE_TEXT"
    daemon.desktop.type_text.assert_called_with("hello world")

    # Test unknown command
    res_unknown = daemon.execute_terminal_command("xyz invalid utterance 123")
    assert res_unknown["status"] == "error"


def test_daemon_command_tell_shut_up_spoken(mock_components):
    daemon, mock_spotify, mock_tts, mock_widget = mock_components

    daemon.process_command("alexa tell pragnay to shut up")
    mock_tts.speak.assert_called_with("Shut up Pragnay", non_blocking=True)
    mock_widget.show_status.assert_called_with(
        "Shut up Pragnay",
        state=CircleState.RESPONDING,
        duration_sec=4.0,
    )


def test_daemon_command_how_are_you_spoken(mock_components):
    daemon, mock_spotify, mock_tts, mock_widget = mock_components

    # English query
    daemon.process_command("alexa how are you")
    spoken_en = mock_tts.speak.call_args[0][0]
    assert spoken_en in SASSY_HOW_ARE_YOU_EN
    mock_widget.show_status.assert_called_with(
        spoken_en,
        state=CircleState.RESPONDING,
        duration_sec=4.0,
    )

    # Hindi query
    daemon.process_command("अलेक्सा कैसे हो")
    spoken_hi = mock_tts.speak.call_args[0][0]
    assert spoken_hi in SASSY_HOW_ARE_YOU_HI
    mock_widget.show_status.assert_called_with(
        spoken_hi,
        state=CircleState.RESPONDING,
        duration_sec=4.0,
    )


def test_daemon_command_open_notepad_spoken(mock_components):
    daemon, mock_spotify, mock_tts, mock_widget = mock_components

    daemon.process_command("alexa open notepad")
    daemon.desktop.launch_notepad.assert_called_once()
    mock_widget.show_status.assert_called_with(
        "Opening Notepad",
        state=CircleState.RESPONDING,
        duration_sec=4.0,
    )


def test_daemon_command_type_text_spoken(mock_components):
    daemon, mock_spotify, mock_tts, mock_widget = mock_components

    daemon.process_command("alexa type meeting notes for tomorrow")
    daemon.desktop.type_text.assert_called_with("meeting notes for tomorrow")
    mock_widget.show_status.assert_called_with(
        "Typed: meeting notes for tomorrow",
        state=CircleState.RESPONDING,
        duration_sec=4.0,
    )


def test_daemon_continuous_dictation(mock_components):
    daemon, mock_spotify, mock_tts, mock_widget = mock_components

    # 1. Start dictation
    daemon.process_command("alexa start typing")
    assert daemon.is_dictating is True
    mock_widget.show_status.assert_called_with(
        "Dictation started. Speak freely, or say 'stop typing' when done.",
        state=CircleState.RESPONDING,
        duration_sec=4.0,
    )

    # 2. Spoken phrases while dictating
    daemon.process_command("this is sentence number one")
    daemon.desktop.type_text.assert_called_with("this is sentence number one")
    assert daemon.is_dictating is True

    daemon.process_command("and here is sentence number two")
    daemon.desktop.type_text.assert_called_with("and here is sentence number two")
    assert daemon.is_dictating is True

    # 3. Stop dictation
    daemon.process_command("stop typing")
    assert daemon.is_dictating is False
    mock_widget.show_status.assert_called_with(
        "Dictation stopped.",
        state=CircleState.RESPONDING,
        duration_sec=4.0,
    )


def test_daemon_find_on_screen_found_and_not_found(mock_components):
    daemon, _, mock_tts, mock_widget = mock_components

    # 1. Target found -> launches pointer overlay and speaks confirmation
    daemon.screen_locator.locate.return_value = TargetLocation(
        x=1885,
        y=54,
        description="Notepad: Close button",
        target_app="Notepad",
        action="close",
        found=True,
        speech="Here is where you click to close Notepad.",
    )
    daemon.process_command("alexa where to click to close notepad")
    daemon.screen_locator.locate.assert_called_once()
    daemon.pointer_overlay.point_to.assert_called_once_with(
        (960, 77),
        (1885, 54),
        label="Notepad: Close button",
    )
    mock_tts.speak.assert_called_with("Here is where you click to close Notepad.", non_blocking=True)
    mock_widget.show_status.assert_called_with(
        "Here is where you click to close Notepad.",
        state=CircleState.RESPONDING,
        duration_sec=4.0,
    )

    # 2. Target not found -> does not trigger overlay, speaks helpful message
    daemon.pointer_overlay.point_to.reset_mock()
    daemon.screen_locator.locate.return_value = TargetLocation(
        x=0,
        y=0,
        description="Notepad is not open",
        target_app="Notepad",
        action="close",
        found=False,
        reason="not_found",
        speech="I couldn't find an open notepad on your screen.",
    )
    res = daemon.execute_terminal_command("where to click to close notepad")
    assert res["status"] == "ok"
    assert res["intent"] == "FIND_ON_SCREEN"
    assert "couldn't find an open notepad" in res["message"].lower()
    daemon.pointer_overlay.point_to.assert_not_called()

    # 3. Target with WindowInfo forwards target_window_id to pointer overlay
    daemon.pointer_overlay.point_to.reset_mock()
    ff_win = WindowInfo(
        caption="Mozilla Firefox",
        resource_class="firefox",
        resource_name="firefox",
        x=4,
        y=40,
        width=1912,
        height=1036,
        client_x=4,
        client_y=40,
        client_width=1912,
        client_height=1036,
        internal_id="{ff-uuid}",
    )
    daemon.screen_locator.locate.return_value = TargetLocation(
        x=1894,
        y=62,
        description="Firefox: Close button",
        target_app="Firefox",
        action="close",
        found=True,
        window=ff_win,
        speech="Here is where you click to close Firefox.",
    )
    daemon.process_command("where i can close firefox")
    daemon.pointer_overlay.point_to.assert_called_once_with(
        (960, 77),
        (1894, 62),
        label="Firefox: Close button",
        target_window_id="{ff-uuid}",
    )


def test_daemon_three_turn_context_and_chaining(mock_components):
    daemon, _, mock_tts, _ = mock_components

    # Turn 1: Open Firefox
    res1 = daemon.execute_terminal_command("open firefox")
    assert res1["intent"] == "OPEN_APP"
    daemon.system.open_app.assert_called_with("firefox")

    # Turn 2: Follow-up referring to "it" -> resolves to firefox
    res2 = daemon.execute_terminal_command("actually minimize it instead")
    assert res2["intent"] == "WINDOW_ACTION"
    daemon.system.window_action.assert_called_with("minimize", "firefox")

    # Turn 3: Follow-up topic shift ("what about notepad?") carries prior action (minimize)
    res3 = daemon.execute_terminal_command("what about notepad?")
    assert res3["intent"] == "WINDOW_ACTION"
    daemon.system.window_action.assert_called_with("minimize", "notepad")

    # Chained multi-step command ("open notepad and type meeting notes")
    with patch("time.sleep"):
        res_chain = daemon.execute_terminal_command("open notepad and type meeting notes")
    daemon.desktop.launch_notepad.assert_called_once()
    daemon.desktop.type_text.assert_called_with("meeting notes")
    assert "meeting notes" in res_chain["message"]


def test_daemon_explicit_click_and_confirmation_safety_gate(mock_components):
    daemon, _, mock_tts, _ = mock_components

    # 1. Safe target ("click ChatGPT tab") -> points ray & clicks cleanly
    daemon.screen_locator.locate.return_value = TargetLocation(
        x=450,
        y=56,
        description="Firefox: 'ChatGPT'",
        target_app="Firefox",
        action="ocr_text",
        found=True,
        speech="Here is ChatGPT in Firefox.",
    )
    with patch("time.sleep"):
        res_safe = daemon.execute_terminal_command("click ChatGPT tab")
    assert res_safe["status"] == "ok"
    daemon.pointer_overlay.point_to.assert_called()
    daemon.desktop.click_at.assert_called_once_with(450, 56, button="left", clicks=1)

    # 2. Risky target ("click Delete") -> points ray, arms confirmation, does NOT click yet!
    daemon.desktop.click_at.reset_mock()
    daemon.screen_locator.locate.return_value = TargetLocation(
        x=800,
        y=320,
        description="Files: 'Delete'",
        target_app="Files",
        action="ocr_text",
        found=True,
        speech="Here is Delete in Files.",
    )
    res_risky = daemon.execute_terminal_command("click Delete")
    assert res_risky["message"].startswith("So you want me to click")
    daemon.desktop.click_at.assert_not_called()

    # Cancel aborts cleanly
    res_cancel = daemon.execute_terminal_command("cancel")
    assert res_cancel["message"] == "Cancelled."
    daemon.desktop.click_at.assert_not_called()

    # Re-trigger risky click and approve -> executes click
    daemon.execute_terminal_command("click Delete")
    res_yes = daemon.execute_terminal_command("confirm")
    assert "Clicked" in res_yes["message"]
    daemon.desktop.click_at.assert_called_once_with(800, 320, button="left", clicks=1)


def test_daemon_approximate_nlu_and_timers(mock_components):
    daemon, _, _, _ = mock_components

    res_dim = daemon.execute_terminal_command("the screen is way too bright turn it down")
    assert res_dim["intent"] == "BRIGHTNESS_DOWN"
    daemon.system.adjust_brightness.assert_called_with(-10)

    res_t = daemon.execute_terminal_command("set a 5 minute timer")
    assert res_t["intent"] == "TIMER_SET"
    assert "5 minutes" in res_t["message"]
    res_tc = daemon.execute_terminal_command("cancel timer")
    assert "cancelled" in res_tc["message"].lower()


def test_daemon_chain_aborts_on_failure_and_pauses_on_confirmation(mock_components):
    daemon, _, _, _ = mock_components

    # 1. Prerequisite app launch fails -> must abort chain before typing!
    daemon.system.open_app.return_value = (False, "I couldn't find an installed app called nonexistentapp.")
    res_fail = daemon.execute_terminal_command("open nonexistentapp and type rm -rf /")
    assert res_fail["ok"] is False
    daemon.desktop.type_text.assert_not_called()

    # 2. Mid-chain destructive close arms confirmation and pauses instead of wiping it on clause 1
    daemon.system.open_app.reset_mock()
    daemon.system.window_candidates.return_value = [MagicMock(caption="Firefox", internal_id="{firefox}")]
    res_conf = daemon.execute_terminal_command("close firefox and open notepad")
    assert "So you want me to close the window Firefox?" in res_conf["message"]
    assert daemon._pending_confirmation is not None
    daemon.desktop.launch_notepad.assert_not_called()
    daemon.execute_terminal_command("ok cancel")
    assert daemon._pending_confirmation is None
    daemon.system.window_candidates.return_value = []

    # 3. Minimizing invalidates pointer so "click there" fails cleanly without OCR fallback
    daemon.screen_locator.locate.return_value = TargetLocation(
        x=1894,
        y=62,
        description="Firefox: Close button",
        target_app="Firefox",
        action="close",
        found=True,
        speech="Here is where you click to close Firefox.",
    )
    daemon.execute_terminal_command("where can i close firefox")
    daemon.system.window_action.return_value = (True, "Minimized Firefox.")
    daemon.execute_terminal_command("minimize firefox")
    daemon.screen_locator.locate.reset_mock()
    res_stale = daemon.execute_terminal_command("click there")
    assert res_stale["ok"] is False
    assert "active screen target" in res_stale["message"].lower()
    daemon.screen_locator.locate.assert_not_called()

    # 4. Post-action window verification aborts typing if window fails to focus
    daemon.desktop.type_text.reset_mock()
    daemon.desktop.launch_notepad.return_value = True
    daemon.system.wait_for_window.return_value = (False, None)
    res_unfocused = daemon.execute_terminal_command("open notepad and type secret text")
    assert res_unfocused["ok"] is False
    assert "did not come into focus" in res_unfocused["message"].lower()
    daemon.desktop.type_text.assert_not_called()


def test_daemon_persistent_routines_save_run_list_and_delete(mock_components):
    daemon, _, _, _ = mock_components

    res_save = daemon.execute_terminal_command("remember work mode means open firefox and snap firefox right")
    assert res_save["ok"] is True
    assert "work mode" in res_save["message"]

    res_list = daemon.execute_terminal_command("list my routines")
    assert "work mode" in res_list["message"]

    daemon.system.open_app.reset_mock()
    daemon.system.window_action.reset_mock()
    res_run = daemon.execute_terminal_command("work mode")
    assert res_run["ok"] is True
    daemon.system.open_app.assert_called_once_with("firefox")
    daemon.system.window_action.assert_called_once_with("snap_right", "firefox")

    res_del = daemon.execute_terminal_command("forget routine work mode")
    assert res_del["ok"] is True
    res_list_empty = daemon.execute_terminal_command("list my routines")
    assert "no saved routines" in res_list_empty["message"].lower()

    res_sys = daemon.execute_terminal_command("system status")
    assert res_sys["ok"] is True
    assert res_sys["intent"] == "SYSTEM_STATUS"
    assert "cpu load" in res_sys["message"].lower()
    assert "disk usage" in res_sys["message"].lower()

    res_web = daemon.execute_terminal_command("what is the melting point of gallium")
    assert res_web["ok"] is True
    assert res_web["intent"] == "WEB_SEARCH"
    assert "29.76" in res_web["message"]

    res_prof = daemon.execute_terminal_command("set power profile to performance")
    assert res_prof["ok"] is True
    assert res_prof["intent"] == "POWER_PROFILE"

    res_fan = daemon.execute_terminal_command("increase fan speed")
    assert res_fan["ok"] is False
    assert res_fan["intent"] == "UNSUPPORTED_HARDWARE"
    assert "power profiles" in res_fan["message"].lower()


def test_daemon_full_complex_joined_workspace_command(mock_components):
    daemon, _, _, _ = mock_components
    w1 = WindowInfo("kitty 1", "kitty", "kitty", 0, 36, 900, 700, 0, 64, 900, 672, internal_id="{k1}")
    w2 = WindowInfo("kitty 2", "kitty", "kitty", 100, 36, 900, 700, 100, 64, 900, 672, internal_id="{k2}")
    daemon.system.open_app_instances.return_value = (True, "Opening 2 terminal windows.", [w1, w2])
    daemon.desktop.type_text.return_value = True

    full_cmd = (
        "Alexa, open 2 terminals and open chrome, put chrome on the right side "
        "and the two terminals on the left 50/50 then open antigravity cli on one of the terminals"
    )
    res = daemon.execute_terminal_command(full_cmd)
    assert res["ok"] is True
    assert res["intent"] == "RUN_IN_TERMINAL"
    assert "antigravity" in res["message"].lower()

    daemon.system.open_app_instances.assert_called_once_with("terminal", count=2)
    daemon.system.open_app.assert_called_once_with("chrome")
    daemon.system.window_action.assert_any_call("snap_right", "chrome")
    daemon.system.split_windows_half.assert_called_once_with("left", "terminal", window_ids=["{k1}", "{k2}"])
    daemon.system.window_action.assert_any_call("focus", "terminal", instance_index=0, window_id="{k1}")
    daemon.desktop.type_text.assert_called_once_with("antigravity", append_space=False)
    daemon.desktop.press_key.assert_called_once_with("enter")

    # Risky terminal CLI command must gate behind confirmation and NOT type immediately
    daemon.desktop.type_text.reset_mock()
    res_danger = daemon.execute_terminal_command("open 2 terminals and run rm -rf / in terminal 1")
    assert "Confirm running" in res_danger["message"]
    assert daemon._pending_confirmation is not None
    daemon.desktop.type_text.assert_not_called()
    daemon.execute_terminal_command("cancel")


def test_daemon_non_consecutive_plural_context_and_clarification_questions(mock_components):
    daemon, _, _, _ = mock_components
    w1 = WindowInfo("kitty 1", "kitty", "kitty", 0, 36, 900, 700, 0, 64, 900, 672, internal_id="{k1}")
    w2 = WindowInfo("kitty 2", "kitty", "kitty", 100, 36, 900, 700, 100, 64, 900, 672, internal_id="{k2}")
    daemon.system.open_app_instances.return_value = (True, "Opening 2 terminal windows.", [w1, w2])
    daemon.desktop.type_text.return_value = True

    # Non-consecutive Turn 1 -> Turn 2 using "one of them"
    daemon.execute_terminal_command("open two terminals")
    res_follow = daemon.execute_terminal_command("open antigravity cli in one of them")
    assert res_follow["ok"] is True
    assert res_follow["intent"] == "RUN_IN_TERMINAL"
    daemon.desktop.type_text.assert_called_with("antigravity", append_space=False)

    # Rare self-clarification: "set a timer" -> Alexa asks "For how long?" -> "10 seconds"
    res_q = daemon.execute_terminal_command("set a timer")
    assert res_q["intent"] == "CLARIFICATION"
    assert "how long" in res_q["message"].lower()
    res_ans = daemon.execute_terminal_command("10 seconds")
    assert "10 seconds" in res_ans["message"]
    daemon.execute_terminal_command("cancel timer")

    # Rare self-clarification: "minimize window" with no active context -> "Which app or window?" -> "firefox"
    daemon.context.clear()
    res_win_q = daemon.execute_terminal_command("minimize window")
    assert daemon._pending_clarification is not None
    assert "which" in res_win_q["message"].lower()
    res_win_a = daemon.execute_terminal_command("firefox")
    daemon.system.window_action.assert_any_call("minimize", "firefox")
    assert res_win_a["ok"] is True

    # "alexa turn off" / "turn on" toggles wake word listening just like the tray icon
    res_off = daemon.execute_terminal_command("alexa turn off")
    assert res_off["ok"] is True
    assert res_off["intent"] == "STOP_LISTENING"
    assert daemon.voice_engine.is_wake_word_enabled is False
    assert daemon.ipc.enabled is False

    res_on = daemon.execute_terminal_command("turn on")
    assert res_on["ok"] is True
    assert res_on["intent"] == "START_LISTENING"
    assert daemon.voice_engine.is_wake_word_enabled is True
    assert daemon.ipc.enabled is True

    # Spoken history recall: "what did i say previously" -> "no like before that one"
    daemon.context.clear()
    daemon.execute_terminal_command("what time is it")
    daemon.execute_terminal_command("system status")
    res_h1 = daemon.execute_terminal_command("repeat what i said previously")
    assert res_h1["ok"] is True and "system status" in res_h1["message"].lower()
    res_h2 = daemon.execute_terminal_command("no like before that one")
    assert res_h2["ok"] is True and "what time is it" in res_h2["message"].lower()
    res_h3 = daemon.execute_terminal_command("the one before that")
    assert res_h3["ok"] is False and "far back" in res_h3["message"].lower()




def test_radio_control_requires_one_confirmation_and_reports_failure(mock_components):
    daemon, _, _, _ = mock_components
    daemon.system.radio_power.return_value = (True, "Wi-Fi is on.")
    daemon.system.set_radio_power.return_value = (False, "Could not turn Wi-Fi off.")

    result = daemon.execute_terminal_command("toggle wifi then open firefox")
    assert result["message"] == "Confirm turning Wi-Fi off?"
    daemon.system.set_radio_power.assert_not_called()
    daemon.system.open_app.assert_not_called()

    result = daemon.execute_terminal_command("yes")
    assert result["ok"] is False
    assert result["message"] == "Could not turn Wi-Fi off."
    daemon.execute_terminal_command("yes")
    daemon.system.set_radio_power.assert_called_once_with("wifi", False)
    daemon.system.open_app.assert_not_called()


def test_radio_confirmation_cancels_expires_and_supports_voice(mock_components):
    daemon, _, _, _ = mock_components
    daemon.system.radio_power.return_value = (False, "Bluetooth is off.")
    daemon.system.set_radio_power.return_value = (True, "Bluetooth is on.")
    daemon.execute_terminal_command("enable Bluetooth")
    daemon.execute_terminal_command("yes, cancel")
    daemon.system.set_radio_power.assert_not_called()
    daemon.execute_terminal_command("enable Bluetooth")
    daemon._pending_confirmation.expires_at = 0
    daemon.execute_terminal_command("yes")
    daemon.system.set_radio_power.assert_not_called()
    daemon.execute_terminal_command("enable Bluetooth")
    daemon.execute_terminal_command("bluetooth status")
    daemon.execute_terminal_command("yes")
    daemon.system.set_radio_power.assert_not_called()
    daemon.execute_terminal_command("enable Bluetooth")
    result = daemon.execute_terminal_command("Okay Alexa, open Firefox")
    assert result["intent"] == "OPEN_APP"
    daemon.system.set_radio_power.assert_not_called()

    assert daemon.process_command("enable Bluetooth")
    assert daemon.process_command("confirm")
    daemon.system.set_radio_power.assert_called_once_with("bluetooth", True)


def test_clipboard_readout_keeps_payload_off_shared_surfaces(mock_components, caplog):
    daemon, _, tts, widget = mock_components
    copied = "Clipboard test phrase"
    daemon.desktop.read_clipboard_text.return_value = (True, copied)
    assert daemon.process_command("read what I copied")
    tts.speak.assert_called_once_with(copied, non_blocking=True, local_only=True)
    widget.show_status.assert_called_once_with("Clipboard text ready.", state=CircleState.RESPONDING, duration_sec=4.0)
    assert copied not in daemon.ipc.current_text
    assert copied not in caplog.text

    tts.speak.reset_mock()
    result = daemon.execute_terminal_command("read what I copied")
    assert result["message"] == copied
    tts.speak.assert_not_called()
    daemon.lockscreen_monitor = MagicMock(is_locked=True)
    daemon.desktop.read_clipboard_text.reset_mock()
    assert daemon.process_command("read what I copied") is False
    daemon.desktop.read_clipboard_text.assert_not_called()


def test_clipboard_search_and_chrome_use_existing_daemon_services(mock_components):
    daemon, _, tts, _ = mock_components
    daemon.desktop.read_clipboard_text.return_value = (True, "water cycle")
    daemon.web_search.answer_clipboard_query.return_value = (True, "Water evaporates, condenses and falls again.")
    result = daemon.execute_terminal_command("look up what I copied")
    assert result["message"].startswith("Water evaporates")
    daemon.web_search.answer_clipboard_query.assert_called_once_with("water cycle")
    tts.speak.assert_not_called()
    assert daemon.ipc.current_text == "Clipboard lookup finished."

    daemon.system.open_in_chrome.return_value = (True, "Opening example.com in Chrome.")
    daemon.context.record_turn("open firefox", "OPEN_APP", app="firefox", target_action="open")
    assert daemon.process_command("open https://example.com/it/Case?Topic=that in chrome")
    daemon.system.open_in_chrome.assert_called_once_with("https://example.com/it/Case?Topic=that")

    result = daemon.execute_terminal_command("open that page in Chrome")
    assert result["intent"] == "OPEN_CONTEXT_LINK"
    assert result["confirmation_required"]
    daemon.system.open_in_chrome.assert_called_once()
    assert daemon.execute_terminal_command("yes")["ok"]
    daemon.system.open_in_chrome.assert_called_with("https://example.com/it/Case?Topic=that")
    result = daemon.execute_terminal_command("what about ChatGPT?")
    assert result["intent"] == "OPEN_IN_CHROME"
    daemon.system.open_in_chrome.assert_called_with("ChatGPT")


@pytest.mark.parametrize(("radio", "phrase", "name", "identifier"), [
    ("wifi", "connect wifi to Home Office", "Home Office", "12345678-1234-1234-1234-123456789abc"),
    ("bluetooth", "connect bluetooth Pixel Buds", "Pixel Buds", "00:11:22:33:44:55"),
])
def test_saved_connection_uses_one_explicit_confirmation(mock_components, radio, phrase, name, identifier):
    from src.desktop.system_controller import SavedNetworkTarget

    daemon, _, tts, _ = mock_components
    target = SavedNetworkTarget(radio, identifier, name)
    daemon.system.find_saved_network.return_value = (target, "")
    daemon.system.connect_saved_network.return_value = (True, f"Connected to {name}.")

    result = daemon.execute_terminal_command(phrase + " then open Chrome")
    assert result["message"].startswith("Confirm connecting")
    assert name in result["message"]
    tts.speak.assert_called_with(result["message"], non_blocking=True, local_only=True)
    daemon.system.open_app.assert_not_called()
    daemon.system.connect_saved_network.assert_not_called()

    assert daemon.execute_terminal_command("yes, cancel")["ok"] is False
    daemon.system.connect_saved_network.assert_not_called()
    daemon.execute_terminal_command(phrase)
    daemon._pending_confirmation.expires_at = 0
    daemon.execute_terminal_command("yes")
    daemon.system.connect_saved_network.assert_not_called()

    daemon.execute_terminal_command(phrase)
    result = daemon.execute_terminal_command("confirm")
    assert result["ok"] is True
    assert result["message"] == f"Connected to {name}."
    tts.speak.assert_called_with(result["message"], non_blocking=True, local_only=True)
    daemon.system.connect_saved_network.assert_called_once_with(target)
    daemon.system.find_saved_network.assert_called_with(radio, name)
    daemon.system.open_app.assert_not_called()


def test_unknown_saved_connection_does_not_arm_confirmation(mock_components):
    daemon, _, _, _ = mock_components
    daemon.system.find_saved_network.return_value = (None, "I couldn't find the saved Wi-Fi profile.")
    result = daemon.execute_terminal_command("connect wifi Unknown")
    assert result["ok"] is False
    assert daemon._pending_confirmation is None
    daemon.system.connect_saved_network.assert_not_called()


def test_tab_guidance_clears_generic_click_target_and_never_points_to_window_close(mock_components):
    from src.desktop.browser_controller import BrowserResult

    daemon, _, _, _ = mock_components
    daemon.browser_tabs = MagicMock()
    daemon.context.record_turn("find close chrome", "FIND_ON_SCREEN", app="chrome",
                               target_action="close", target_point=(1900, 30))
    daemon.browser_tabs.execute.return_value = BrowserResult(
        True, "Here is the close button on that Chrome tab.",
        location=TargetLocation(170, 35, "Chrome: Close tab", "Chrome", "close_tab"),
    )
    result = daemon.execute_terminal_command("where can i close my current chrome tab")
    assert result["ok"] is True
    assert result["intent"] == "BROWSER_TAB"
    assert daemon.pointer_overlay.point_to.call_args.args[1] == (170, 35)
    daemon.screen_locator.locate.assert_not_called()
    assert daemon.execute_terminal_command("click there")["ok"] is False
    daemon.desktop.click_at.assert_not_called()


def test_close_it_after_a_browser_switch_stays_in_tab_scope_and_requires_confirmation(mock_components):
    from src.desktop.browser_controller import BrowserResult, TabCloseRequest

    daemon, _, _, _ = mock_components
    daemon.browser_tabs = MagicMock()
    daemon.browser_tabs.execute.return_value = BrowserResult(True, "Switched to YouTube.")
    assert daemon.process_command("switch my tab to youtube in chrome")
    assert daemon.context.resolve_text("where can I close it?") == "where to close the current Chrome tab"

    request = TabCloseRequest("chrome1", "/youtube", "YouTube", True)
    daemon.browser_tabs.execute.return_value = BrowserResult(True, "Confirm closing the Chrome tab YouTube?", close_request=request)
    result = daemon.execute_terminal_command("close it")
    assert result["confirmation_required"]
    assert daemon.browser_tabs.execute.call_args.args[0].action == "close"
    daemon.browser_tabs.confirm_close.assert_not_called()
    daemon.system.window_action.assert_not_called()

    daemon.browser_tabs.confirm_close.return_value = (True, "Closed the Chrome tab.")
    assert daemon.execute_terminal_command("yes")["message"] == "Closed the Chrome tab."
    daemon.browser_tabs.confirm_close.assert_called_once_with(request, from_terminal=True)
    daemon.system.window_action.assert_not_called()


def test_help_intent_replies_with_capabilities(mock_components):
    daemon, _, _, _ = mock_components
    assert daemon.process_command("alexa what all can you do for me") is True
    daemon.spotify.ensure_running.assert_not_called()
    daemon.tts.speak.assert_called()
    spoken = daemon.tts.speak.call_args.args[0]
    assert "Spotify" in spoken and "Chrome" in spoken

    res = daemon.execute_terminal_command("what can you do")
    assert res["status"] == "ok"
    assert res["intent"] == "HELP"
    assert "Spotify" in res["message"]


def test_notes_record_discussion_without_dispatching_and_finalize_through_cli(mock_components, tmp_path, monkeypatch):
    from src.desktop.notes_session import LiveNotesSession

    daemon, _, _, _ = mock_components
    monkeypatch.setattr(
        "src.daemon.LiveNotesSession",
        lambda **kwargs: LiveNotesSession(lambda: [], MagicMock(), tmp_path, launch_editor=False),
    )
    daemon.voice_engine._whisper_model = MagicMock()
    daemon.voice_engine.set_notes_mode = MagicMock(return_value=True)
    result = daemon.execute_terminal_command("start taking notes")
    assert result["ok"] is True
    session = daemon._notes_session
    daemon.on_notes_chunk_captured("Open Firefox. We should check the build.")
    daemon.system.open_app.assert_not_called()
    assert "**Action:**" in session.shadow_path.read_text()
    report = daemon.execute_terminal_command("stop taking notes")
    assert report["ok"] is True
    assert "**Summary:**" in session.path.read_text()
    assert daemon._notes_session is None
    assert not session.shadow_path.exists()
    assert daemon.voice_engine.set_notes_mode.call_args_list == [call(True), call(False)]


def test_telemetry_alert_suppressed_when_wake_word_disabled(mock_components):
    daemon, _, tts, widget = mock_components
    daemon.voice_engine.set_wake_word_enabled(False)
    daemon._on_telemetry_alert("Heads up: root disk usage is high at 96 percent.")
    tts.speak.assert_not_called()
    widget.show_status.assert_not_called()

    daemon.voice_engine.set_wake_word_enabled(True)
    daemon._on_telemetry_alert("Heads up: root disk usage is high at 96 percent.")
    tts.speak.assert_called_once()
    widget.show_status.assert_called_once()


def test_read_screen_reads_active_window_and_supports_google_lens(mock_components, monkeypatch):
    daemon, _, _, _ = mock_components
    monkeypatch.setattr(
        daemon.screen_reader,
        "capture_snapshot",
        lambda **kwargs: ScreenSnapshot("Konsole", "Build Log"),
    )
    res = daemon.execute_terminal_command("what's on my screen")
    assert res["ok"] is True
    assert res["intent"] == "READ_SCREEN"
    assert "Konsole" in res["message"]

    daemon.system.open_in_chrome.return_value = (True, "Opening lens.google.com in Chrome.")
    lens_res = daemon.execute_terminal_command("open google lens")
    assert lens_res["ok"] is True
    daemon.system.open_in_chrome.assert_called_once_with("https://lens.google.com/")


def test_check_link_safety_on_clipboard_and_screen_stays_offline(mock_components, monkeypatch):
    daemon, _, _, _ = mock_components
    daemon.desktop.read_clipboard_text.return_value = (True, "https://xn--pple-43d.com/login")
    res = daemon.execute_terminal_command("is what i copied safe")
    assert res["ok"] is True
    assert res["intent"] == "CHECK_LINK_SAFETY"
    assert "Unsafe" in res["message"]
    daemon.system.open_in_chrome.assert_not_called()
    daemon.web_search.answer_query.assert_not_called()

    monkeypatch.setattr(daemon.screen_reader, "check_link_safety", lambda _q: (True, "Caution: Uses URL shortener (bit.ly)."))
    res2 = daemon.execute_terminal_command("is this link safe")
    assert res2["ok"] is True
    assert "Caution" in res2["message"]
    daemon.system.open_in_chrome.assert_not_called()


def test_daemon_opens_firefox_then_caches_dense_screen_for_clarification(mock_components, monkeypatch):
    daemon, _, _, _ = mock_components
    lines = [f"Build output row {i}" for i in range(12)]
    capture = MagicMock(return_value=ScreenSnapshot("Firefox", "Build output", visible_lines=lines))
    monkeypatch.setattr(daemon.screen_reader, "capture_snapshot", capture)
    result = daemon.execute_terminal_command("open firefox and read what's on my screen")
    assert result["ok"] and result["intent"] == "READ_SCREEN"
    daemon.system.open_app.assert_called_once_with("firefox")
    daemon.system.wait_for_window.assert_called_once_with("firefox", timeout_sec=2.0, require_active=True)
    assert "12 lines of text" in result["message"]
    assert "quick summary" in result["message"]
    result = daemon.execute_terminal_command("everything")
    assert result["ok"] and result["intent"] == "CLARIFICATION"
    assert result["message"].splitlines()[1:] == lines
    capture.assert_called_once()


def test_daemon_pointer_and_history_stay_local(mock_components, monkeypatch):
    daemon, _, _, _ = mock_components
    inspect = MagicMock(return_value=(True, "Your mouse is at (123, 456)."))
    monkeypatch.setattr(daemon.screen_reader, "inspect_under_pointer", inspect)
    monkeypatch.setattr(daemon.screen_reader, "describe_pointer_motion", lambda: (True, "Your mouse is moving."))
    monkeypatch.setattr(daemon.screen_reader, "describe_history", lambda: (True, "Before this, you were in Konsole."))
    assert "(123, 456)" in daemon.execute_terminal_command("where is my mouse")["message"]
    inspect.assert_called_once_with(position_only=True)
    assert daemon.process_command("what's under my mouse") is True
    inspect.assert_called_with(position_only=False)
    assert "moving" in daemon.execute_terminal_command("am I moving my mouse")["message"]
    assert "Konsole" in daemon.execute_terminal_command("what did I have open before this")["message"]
    daemon.web_search.answer_query.assert_not_called()


def test_daemon_context_link_checks_and_binds_confirmations(mock_components, monkeypatch):
    daemon, _, _, _ = mock_components
    open_chrome = daemon.system.open_in_chrome
    open_chrome.return_value = (True, "Opening in Chrome.")
    daemon.context.record_turn("open Firefox", "OPEN_APP", app="firefox")

    daemon.context.remember_screen_link(None, "https://bit.ly/example")
    result = daemon.execute_terminal_command("open the qr link")
    assert result["confirmation_required"] and "bit.ly" in result["message"]
    assert "shortener" in result["message"]
    open_chrome.assert_not_called()

    # Bind the confirmation to the URL the user heard.
    daemon.context.remember_screen_link("https://other.example/new")
    assert daemon.process_command("yes") is True
    open_chrome.assert_called_once_with("https://bit.ly/example")
    open_chrome.reset_mock()

    daemon.context.remember_screen_link("https://example.com/download.exe")
    result = daemon.execute_terminal_command("open that link in chrome")
    assert result["ok"] is False and "Blocked example.com" in result["message"]
    assert daemon.execute_terminal_command("yes")["ok"] is False
    open_chrome.assert_not_called()
    assert daemon.execute_terminal_command("open unsafe link")["ok"] is True
    open_chrome.assert_called_once_with("https://example.com/download.exe")
    open_chrome.reset_mock()

    daemon.context.remember_screen_link("https://example.com@other.example/")
    result = daemon.execute_terminal_command("open that link")
    assert not result["ok"] and not result["confirmation_required"] and "userinfo" in result["message"]

    scan = MagicMock(return_value=("https://example.com/read", "Link", "Firefox"))
    monkeypatch.setattr(daemon.screen_reader, "find_link", scan)
    assert daemon.execute_terminal_command("open the link on my screen")["confirmation_required"]
    scan.assert_called_once_with(source="screen")
    open_chrome.assert_not_called()
    assert daemon.execute_terminal_command("yes")["ok"]
    open_chrome.assert_called_once_with("https://example.com/read")


def test_reminder_fuzzy_readback_and_exact_time_choice(mock_components):
    daemon, _, _, _ = mock_components
    now = datetime(2026, 12, 14, 18, tzinfo=timezone.utc).timestamp()
    daemon.reminders._clock = lambda: now
    daemon.reminders._timezone = timezone.utc
    assert daemon.execute_terminal_command("remind me tomorrow at 9 am to call Mom")["ok"]

    prompt = daemon.execute_terminal_command("cancel my call reminder")
    assert prompt["message"] == "So you want me to cancel tomorrow's 9:00 AM reminder to call Mom?"
    assert prompt["confirmation_required"]
    assert len(daemon.memory.list_pending_reminders()) == 1
    assert daemon.execute_terminal_command("no")["message"] == "Cancelled."

    assert daemon.execute_terminal_command("remind me tomorrow at 5 pm to call Mom")["ok"]
    prompt = daemon.execute_terminal_command("cancel reminder for call Mom")
    assert "The 9:00 AM reminder or the 5:00 PM one?" in prompt["message"]
    assert daemon.execute_terminal_command("the 9 AM one")["message"] == "Cancelled reminder 1 for call Mom."
    listed = daemon.execute_terminal_command("what are my reminders")
    assert listed["intent"] == "REMINDER_LIST" and not listed["confirmation_required"]
    assert "5:00 PM" in listed["message"] and "9:00 AM" not in listed["message"]
    assert daemon.execute_terminal_command("cancel reminder #2")["message"] == "Cancelled reminder 2 for call Mom."


def test_reminder_confirmation_expires_and_cannot_retarget(mock_components):
    daemon, _, _, _ = mock_components
    assert daemon.execute_terminal_command("remind me in 1 hour to call Mom")["ok"]
    assert daemon.execute_terminal_command("cancel that reminder")["confirmation_required"]
    daemon._pending_confirmation.expires_at = 0
    assert "expired" in daemon.execute_terminal_command("yes")["message"]
    assert len(daemon.memory.list_pending_reminders()) == 1
    assert daemon.execute_terminal_command("cancel my call reminder")["confirmation_required"]
    assert daemon.reminders.cancel("1")[0]
    assert daemon.reminders.schedule("in 2 hours to call Mom")[0]
    assert not daemon.execute_terminal_command("yes")["ok"]
    assert [entry.id for entry in daemon.memory.list_pending_reminders()] == [2]


def test_link_readback_aborts_after_same_context_slot_changes(mock_components):
    daemon, _, _, _ = mock_components
    daemon.context.remember_screen_link("https://bit.ly/original")
    result = daemon.execute_terminal_command("open that link")
    assert result["message"].startswith("So you want me to open the bit.ly link in Chrome?")
    daemon.context.remember_screen_link("https://bit.ly/different")
    assert "changed" in daemon.execute_terminal_command("yes")["message"]
    daemon.system.open_in_chrome.assert_not_called()
    daemon.system.open_in_chrome.return_value = (True, "Opened bit.ly.")
    assert daemon.execute_terminal_command("open the link before that")["confirmation_required"]
    assert daemon.execute_terminal_command("yes")["ok"]
    daemon.system.open_in_chrome.assert_called_once_with("https://bit.ly/original")


def test_join_it_reads_back_real_meet_state_and_rechecks_after_yes(mock_components):
    daemon, _, _, _ = mock_components
    room = "https://meet.google.com/abc-defg-hij"
    chrome = MagicMock(internal_id="window-a")
    node = MagicMock()
    iface = node.get_action_iface.return_value
    iface.get_n_actions.return_value = 1
    iface.get_action_name.return_value = "click"
    iface.do_action.return_value = True
    join = PageControl("Join now", "push button", TabControl(node, None), True)
    camera = PageControl("Turn on camera", "push button", TabControl(None, None), True)
    mic_on = PageControl("Turn off microphone", "push button", TabControl(None, None), True)
    mic_off = PageControl("Turn on microphone", "push button", TabControl(None, None), True)
    daemon.screen_locator.active_chrome_page.return_value = chrome, ChromePage(room, (mic_on, camera, join))
    daemon.screen_locator.wait_for_ui_target.return_value = chrome, ChromePage(room, (mic_on, camera, join)), join

    result = daemon.execute_terminal_command("join it")
    assert result["message"] == "So you want me to join the current Google Meet with your mic on and camera off?"
    assert result["confirmation_required"]
    iface.do_action.assert_not_called()
    daemon.screen_locator.active_chrome_page.return_value = chrome, ChromePage(room, (mic_off, camera, join))
    assert "state changed" in daemon.execute_terminal_command("yes")["message"]
    iface.do_action.assert_not_called()
    assert "mic off and camera off" in daemon.execute_terminal_command("join the meeting")["message"]
    assert daemon.execute_terminal_command("yes")["ok"]
    iface.do_action.assert_called_once_with(0)


def test_ambiguous_tab_choice_keeps_its_id_after_tab_order_changes(mock_components):
    daemon, _, _, _ = mock_components
    window = MagicMock(internal_id="chrome-1", caption="GitHub Project")
    daemon.screen_locator.chrome_window.return_value = window

    def make_tab(title, identity, selected):
        node = MagicMock()
        iface = node.get_action_iface.return_value
        iface.get_n_actions.return_value = 1
        iface.get_action_name.return_value = "click"
        iface.do_action.return_value = True
        return BrowserTab(identity, title, selected, TabControl(node, None), TabControl(node, None)), iface

    github, gh = make_tab("GitHub Project", "gh", True)
    docs, doc = make_tab("Docs Project", "docs", False)
    daemon.screen_locator.read_chrome_tabs.side_effect = [
        BrowserTabStrip((github, docs)), BrowserTabStrip((docs, github)), BrowserTabStrip((docs,)),
    ]
    result = daemon.execute_terminal_command("close the project tab")
    assert "The GitHub Project tab or the Docs Project tab?" in result["message"]
    gh.do_action.assert_not_called()
    assert daemon.execute_terminal_command("the first one")["ok"]
    gh.do_action.assert_called_once_with(0)
    doc.do_action.assert_not_called()


def test_ambiguous_windows_and_pronoun_close_bind_the_verified_window(mock_components):
    daemon, _, _, _ = mock_components
    one = MagicMock(internal_id="{one}", caption="Report — Firefox")
    two = MagicMock(internal_id="{two}", caption="Docs — Firefox")
    daemon.system.window_candidates.return_value = [one, two]
    daemon.system.act_on_window.return_value = (True, "Closed the selected Firefox window.")
    result = daemon.execute_terminal_command("close firefox")
    assert "Report — Firefox" in result["message"] and "Docs — Firefox" in result["message"]
    assert daemon.execute_terminal_command("the second one")["ok"]
    daemon.system.act_on_window.assert_called_once_with("close", two)
    daemon.system.act_on_window.reset_mock()
    daemon.context.record_turn("find the report", "FIND_ON_SCREEN", app="firefox", window_id="{one}")
    daemon.system.window_candidates.return_value = [one]
    result = daemon.execute_terminal_command("close it")
    assert result["message"] == "So you want me to close the window Report — Firefox?"
    daemon.system.window_candidates.assert_called_with("firefox", window_id="{one}")
    daemon.system.act_on_window.assert_not_called()
    assert daemon.execute_terminal_command("yes")["ok"]
    daemon.system.act_on_window.assert_called_once_with("close", one)


def test_click_it_reads_back_and_rejects_a_moved_control(mock_components):
    daemon, _, _, _ = mock_components
    daemon.screen_locator.locate.return_value = TargetLocation(80, 32, "Save", "Editor", "a11y_widget")
    assert daemon._handle_find_on_screen("where is the Save button", speak=False)[0]
    result = daemon.execute_terminal_command("click it")
    assert result["message"] == "So you want me to click Save?"
    assert result["confirmation_required"]
    daemon.screen_locator.locate.return_value = TargetLocation(95, 32, "Save", "Editor", "a11y_widget")
    assert "changed" in daemon.execute_terminal_command("yes")["message"]
    daemon.desktop.click_at.assert_not_called()


def test_daemon_static_safety_remembers_target_and_opt_in_redirect_check(mock_components, monkeypatch):
    daemon, _, _, _ = mock_components
    peek = MagicMock(return_value="Preview reached example.com.")
    monkeypatch.setattr("src.vision.screen_reader.peek_url_redirects", peek)
    result = daemon.execute_terminal_command("is https://bit.ly/test safe")
    assert "Caution" in result["message"]
    peek.assert_not_called()
    assert daemon.context.recent_screen_link() == "https://bit.ly/test"
    result = daemon.execute_terminal_command("check redirects for that link")
    assert "Preview reached example.com" in result["message"]
    peek.assert_called_once_with("https://bit.ly/test")
    daemon.system.open_in_chrome.assert_not_called()


def test_pending_reminder_alerts_respect_wake_pause_and_notes(mock_components):
    daemon, _, tts, _ = mock_components
    daemon.execute_terminal_command("remind me in 20 minutes to call Mom")
    listed = daemon.execute_terminal_command("what are my reminders")
    assert listed["ok"] and "call Mom" in listed["message"]
    tts.speak.reset_mock()
    daemon.set_wake_word_enabled(False)
    daemon._on_reminder_due("Reminder. Call Mom.")
    tts.speak.assert_not_called()
    daemon.set_wake_word_enabled(True)
    daemon._notes_session = MagicMock()
    try:
        daemon._on_reminder_due("Reminder. Check the build.")
        tts.speak.assert_not_called()
    finally:
        daemon._notes_session = None
    daemon._on_reminder_due("Reminder. Call Mom.")
    tts.speak.assert_called_once_with("Reminder. Call Mom.", non_blocking=True, local_only=True)


def test_google_meet_macro_waits_pastes_and_joins_after_verifying_media_off(mock_components, caplog):
    daemon, _, _, _ = mock_components
    events = []
    window = MagicMock(internal_id="chrome-1")
    state = {"room": "", "mic": True, "cam": False, "focus": False}

    def action(name, callback):
        node = MagicMock()
        iface = node.get_action_iface.return_value
        iface.get_n_actions.return_value = 1
        iface.get_action_name.return_value = "click"
        def execute(_):
            events.append(name)
            callback()
            return True
        iface.do_action.side_effect = execute
        return TabControl(node, None)

    field = MagicMock()
    field.get_component_iface.return_value.grab_focus.side_effect = lambda: state.update(focus=True) or True
    submit = action("submit code", lambda: state.update(room="abc-defg-hij"))
    mic = action("mic off", lambda: state.update(mic=False))
    cam = action("toggle camera", lambda: state.update(cam=True))
    join = action("join", lambda: state.update(joined=True))

    def active_page(*_):
        if not state["room"]:
            controls = (
                PageControl("Enter a code or link", "entry", TabControl(field, None), True, state["focus"]),
                PageControl("Join", "push button", submit, True),
            )
        else:
            controls = (
                PageControl(f"Turn {'off' if state['mic'] else 'on'} microphone (Ctrl+D)", "push button", mic, True),
                PageControl("Turn on camera (Ctrl+E)", "push button", cam, True),
                PageControl("Join now", "push button", join, True),
            )
        return window, ChromePage("https://meet.google.com/" + state["room"], controls)

    def wait_for_target(labels, *, accept_page, roles, **_):
        browser, page = active_page()
        assert accept_page(browser, page)
        control = next(control for control in page.controls if control.label in labels and control.role in roles)
        return browser, page, control

    daemon.screen_locator.active_chrome_page.side_effect = active_page
    daemon.screen_locator.wait_for_ui_target.side_effect = wait_for_target
    daemon.desktop.read_clipboard_text.return_value = (True, "https://meet.google.com/abc-defg-hij?authuser=1")
    def paste_code(value, focused, _send_keys):
        assert value == "abc-defg-hij"
        assert focused()
        events.append("paste code")
        return True

    daemon._notes_clipboard.paste = MagicMock(side_effect=paste_code)
    daemon.system.open_in_chrome.side_effect = lambda _: events.append("open Meet") or (True, "Opening Meet.")

    result = daemon.execute_terminal_command(
        "Open google meet, paste copied code and join the meeting after turning off mic and cam"
    )
    assert result["ok"] and result["intent"] == "MEET_CONTROL"
    assert events == ["open Meet", "paste code", "submit code", "mic off", "join"]
    daemon._notes_clipboard.paste.assert_called_once()
    assert "abc-defg-hij" not in caplog.text
    assert state["joined"]


def test_meet_actions_refuse_locked_screen_and_unknown_clipboard_links(mock_components):
    daemon, _, _, _ = mock_components
    daemon.desktop.read_clipboard_text.return_value = (True, "https://example.com/abc-defg-hij")
    assert not daemon.execute_terminal_command("paste copied code")["ok"]
    daemon.desktop.type_text.assert_not_called()
    daemon.desktop.read_clipboard_text.reset_mock()
    daemon.lockscreen_monitor = MagicMock(is_locked=True)
    assert not daemon.execute_terminal_command("paste clipboard")["ok"]
    daemon.desktop.read_clipboard_text.assert_not_called()


def test_speaker_lock_checks_pcm_before_dispatch_and_cli_can_unlock(mock_components):
    daemon, _, tts, _ = mock_components
    engine = daemon.voice_engine
    verifier = MagicMock()
    engine._speaker_verifier = verifier
    tts.is_speaking.return_value = False
    daemon.on_listening_timeout = MagicMock()
    engine.on_listening_timeout = daemon.on_listening_timeout
    engine.on_authorized_command = daemon._process_captured_command
    engine._transcribe_pcm = MagicMock(return_value="you can listen to others now")
    assert daemon.execute_terminal_command("only listen to me")["ok"]
    assert daemon.memory.get_fact("speaker lock") == "on"

    def command_audio():
        engine.state = VoiceState.RECORDING_COMMAND
        engine._command_start_time = time.monotonic() - (engine.command_timeout + 1)
        engine._mute_until = 0
        return engine.process_audio_chunk(b"\x00\x04" * 16000)

    verifier.verify.return_value = (False, 0.25)
    assert command_audio() is None
    assert engine.speaker_lock_enabled
    engine._transcribe_pcm.assert_not_called()

    verifier.verify.return_value = (True, 0.82)
    assert command_audio() == "you can listen to others now"
    assert not engine.speaker_lock_enabled
    assert daemon.memory.get_fact("speaker lock") == "off"

    assert daemon.execute_terminal_command("only listen to me")["ok"]
    assert daemon.execute_terminal_command("listen to everyone again")["ok"]
    assert not engine.speaker_lock_enabled
    assert verifier.verify.call_count == 2


def test_missing_voiceprint_cannot_enable_lock_and_stop_overall_pauses_capture(mock_components):
    daemon, _, _, _ = mock_components
    engine = daemon.voice_engine
    engine._speaker_verifier = MagicMock()
    engine._speaker_verifier.prepare_lock.side_effect = SpeakerVerificationError("Enroll your voice from a terminal.")
    result = daemon.execute_terminal_command("only listen to me")
    assert not result["ok"] and "Enroll" in result["message"]
    assert not engine.speaker_lock_enabled
    assert daemon.memory.get_fact("speaker lock") is None

    assert daemon.execute_terminal_command("alexa stop overall")["ok"]
    daemon.trigger_manual_wake()
    assert engine.state == VoiceState.IDLE
    assert not engine.is_wake_word_enabled
    assert daemon.execute_terminal_command("turn on")["ok"]
    assert engine.is_wake_word_enabled


def test_link_command_and_confirmation_use_remote_dispatch_only(mock_components, tmp_path, monkeypatch):
    from src.core.link_protocol import LinkAction, new_id
    from src.core.link_store import Peer
    from src.desktop.link_controller import DesktopLinkController

    daemon, _, _, _ = mock_components
    daemon.link = DesktopLinkController(daemon, tmp_path / "link", {})
    phone = Peer(new_id(), "phone", "phone", "a" * 64, "certificate")
    daemon.link.service.store.add_peer(phone)
    send = MagicMock(side_effect=[
        {"ok": False, "message": "So you want me to lock the phone?", "confirm_id": "temporary"},
        {"ok": True, "message": "Phone locked."},
    ])
    monkeypatch.setattr(daemon.link.service, "send", send)
    prompt = daemon.execute_terminal_command("lock my phone")
    assert prompt["confirmation_required"]
    assert "lock the phone" in prompt["message"]
    confirmed = daemon.execute_terminal_command("yes")
    assert confirmed["ok"]
    assert send.call_args_list[0].args == (phone, (LinkAction("LOCK_SCREEN"),))
    assert send.call_args_list[1].kwargs == {
        "op_id": send.call_args_list[0].kwargs["op_id"], "confirm_id": "temporary", "deadline": None,
    }
    daemon.system.lock_screen.assert_not_called()


def test_inbound_link_battery_does_not_enter_local_transcript_dispatch(mock_components, tmp_path, monkeypatch):
    from src.core.link_protocol import LinkAction, new_id
    from src.core.link_store import Peer
    from src.desktop.link_controller import DesktopLinkController

    daemon, _, _, _ = mock_components
    daemon.link = DesktopLinkController(daemon, tmp_path / "link", {})
    peer = Peer(new_id(), "phone", "phone", "a" * 64, "certificate")
    daemon.link.service.store.add_peer(peer)
    monkeypatch.setattr(daemon, "execute_terminal_command", MagicMock())
    linked = daemon.link.service.receiver.receive(peer.device_id, new_id(), {
        "actions": [LinkAction("BATTERY_STATUS").to_dict()],
    })
    assert linked["ok"]
    assert "80 percent" in linked["message"]
    daemon.execute_terminal_command.assert_not_called()
