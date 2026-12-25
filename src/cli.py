"""Terminal client for the Mini Alexa daemon, with offline desktop and media commands."""

from __future__ import annotations

import json
import os
import re
import socket
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:
    from src.core.intent_parser import IntentParser
    from src.core.memory_store import MemoryStore


def get_ipc_socket_path() -> Path:
    """Resolve the UNIX socket path for Mini Alexa IPC."""
    from src.core.ipc_server import default_ipc_dir

    return default_ipc_dir() / "events.sock"


def send_ipc_command(command_text: str, timeout: float = 20.0) -> Optional[Dict[str, Any]]:
    """Return None only when no command could have reached the daemon."""
    from src.core.ipc_server import connect_ipc_client

    sock_path = get_ipc_socket_path()
    sock: Optional[socket.socket] = None
    token: Optional[str] = None
    if hasattr(socket, "AF_UNIX") and sock_path.exists():
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect(str(sock_path))
        except OSError:
            sock.close()
            return None
    else:
        conn = connect_ipc_client(sock_path.parent, timeout=timeout)
        if conn is None:
            return None
        sock, token = conn

    with sock:
        try:
            payload: Dict[str, Any] = {"command": "execute", "text": command_text}
            if token is not None:
                payload["token"] = token
            sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
            with sock.makefile("r", encoding="utf-8") as responses:
                for line in iter(responses.readline, ""):
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(data, dict) and "status" in data:
                        return data
        except OSError:
            pass

    return {"status": "error", "message": "The daemon did not return a result. The command may have run."}


def execute_direct_fallback(command_text: str) -> Dict[str, Any]:
    """Execute local commands when the daemon socket is unavailable."""
    from contextlib import closing
    from src.core.intent_parser import IntentParser
    from src.core.memory_store import MemoryStore

    with closing(MemoryStore()) as memory:
        return _execute_offline(command_text, IntentParser(), memory)


def _execute_offline(
    command_text: str, parser: IntentParser, memory: MemoryStore, routine_depth: int = 0,
) -> Dict[str, Any]:
    from src.core.intent_parser import IntentType, get_capabilities_summary, get_sassy_how_are_you_response

    routine = memory.get_routine(command_text)
    if routine is not None:
        if routine_depth >= 2:
            return {"status": "error", "message": "Maximum routine nesting reached.", "intent": "ROUTINE", "track": None}
        return _execute_offline(routine.command_chain, parser, memory, routine_depth + 1)

    clauses = parser.split_chained_commands(command_text)
    if len(clauses) > 1:
        if any(parser.parse(clause).intent in (IntentType.MEET_CONTROL, IntentType.PASTE_COPIED) for clause in clauses):
            return {"status": "error", "message": "Google Meet and clipboard macros require the Mini Alexa daemon."}
        for index, clause in enumerate(clauses):
            result = _execute_offline(clause, parser, memory, routine_depth)
            if result["status"] != "ok":
                return result
            if index < len(clauses) - 1:
                step = parser.parse(clause)
                target = None
                if step.intent == IntentType.OPEN_NOTEPAD:
                    target = "notepad"
                elif step.intent == IntentType.OPEN_IN_CHROME:
                    target = "chrome"
                elif step.intent == IntentType.OPEN_APP:
                    target = step.query
                elif step.intent == IntentType.WINDOW_ACTION and step.query:
                    action, _, app = step.query.partition(":")
                    if action in ("focus", "restore", "maximize", "snap_left", "snap_right"):
                        target = app
                if target:
                    from PyQt6.QtCore import QCoreApplication
                    from src.desktop.system_controller import SystemController
                    _app = QCoreApplication.instance() or QCoreApplication(["mini-alexa-cli"])
                    ready, _ = SystemController().wait_for_window(target, timeout_sec=2.0, require_active=True)
                    if not ready:
                        return {**result, "status": "error", "message": f"The {target} window did not come into focus."}
        return result

    parsed = parser.parse(command_text)
    success = True
    spotify = None
    track_info = None

    if parsed.intent in (
        IntentType.SEARCH_AND_PLAY,
        IntentType.PLAY_ARTIST,
        IntentType.PLAY_PLAYLIST,
        IntentType.PLAY_RANDOM_MUSIC,
        IntentType.PLAY,
        IntentType.PAUSE,
        IntentType.NEXT,
        IntentType.PREVIOUS,
        IntentType.VOLUME_UP,
        IntentType.VOLUME_DOWN,
        IntentType.SET_VOLUME,
        IntentType.WHAT_IS_PLAYING,
        IntentType.MUTE,
        IntentType.UNMUTE,
        IntentType.TOGGLE_MUTE,
        IntentType.NEXT_VIDEO,
        IntentType.PREVIOUS_VIDEO,
        IntentType.NEXT_PLAYLIST,
        IntentType.PREVIOUS_PLAYLIST,
        IntentType.PLAY_SOMETHING_ELSE,
    ):
        from src.media.spotify_controller import SpotifyController
        spotify = SpotifyController()
        if parsed.intent not in (
            IntentType.NEXT_VIDEO, IntentType.PREVIOUS_VIDEO,
            IntentType.MUTE, IntentType.UNMUTE, IntentType.TOGGLE_MUTE,
        ) and not spotify.ensure_running():
            return {"status": "error", "message": "Failed to launch or connect to Spotify."}

    if parsed.intent == IntentType.SEARCH_AND_PLAY and parsed.query:
        success = spotify.search_and_play(parsed.query)
        msg = f"Playing {parsed.query}" if success else f"Could not find {parsed.query}"

    elif parsed.intent == IntentType.PLAY_ARTIST and parsed.query:
        success = spotify.play_artist(parsed.query)
        msg = f"Playing songs by {parsed.query.title()}" if success else f"Could not find artist {parsed.query}"

    elif parsed.intent == IntentType.PLAY_PLAYLIST and parsed.query:
        if parsed.query.lower() in ("random_personal", "my_playlists", "any_personal"):
            success, name = spotify.play_random_personal_playlist()
            msg = f"Playing your {name} playlist" if success and name else "Playing from your playlists"
        else:
            success = spotify.search_and_play_playlist(parsed.query)
            msg = f"Playing playlist {parsed.query}" if success else f"Could not find playlist {parsed.query}"

    elif parsed.intent == IntentType.PLAY_RANDOM_MUSIC:
        name, resolved_lang = spotify.play_random_music(language=parsed.query or "auto")
        success = bool(name)
        msg = f"Playing {name}" if success else f"Could not play {resolved_lang or 'random'} music."

    elif parsed.intent == IntentType.PLAY:
        success = spotify.play()
        msg = "Resuming Spotify"

    elif parsed.intent == IntentType.PAUSE:
        success = spotify.pause()
        msg = "Paused"

    elif parsed.intent == IntentType.NEXT:
        success = spotify.next()
        msg = "Next track"

    elif parsed.intent == IntentType.PREVIOUS:
        success = spotify.previous()
        msg = "Previous track"

    elif parsed.intent == IntentType.VOLUME_UP:
        step = parsed.value or 10
        success = spotify.volume_up(step)
        vol, _ = spotify.get_volume()
        msg = f"Volume {int(vol * 100)}%"

    elif parsed.intent == IntentType.VOLUME_DOWN:
        step = parsed.value or 10
        success = spotify.volume_down(step)
        vol, _ = spotify.get_volume()
        msg = f"Volume {int(vol * 100)}%"

    elif parsed.intent == IntentType.SET_VOLUME and parsed.value is not None:
        success = spotify.set_volume(parsed.value)
        msg = f"Volume {parsed.value}%"

    elif parsed.intent in (IntentType.MUTE, IntentType.UNMUTE):
        muted = parsed.intent == IntentType.MUTE
        success = spotify.set_mute(muted)
        msg = "Muted" if muted else "Unmuted"

    elif parsed.intent == IntentType.TOGGLE_MUTE:
        success = spotify.toggle_mute()
        _, muted = spotify.get_volume()
        msg = "Muted" if muted else "Unmuted"

    elif parsed.intent in (IntentType.NEXT_VIDEO, IntentType.PREVIOUS_VIDEO):
        next_video = parsed.intent == IntentType.NEXT_VIDEO
        success = spotify.video_next() if next_video else spotify.video_previous()
        msg = "Next video" if next_video else "Previous video"

    elif parsed.intent in (IntentType.NEXT_PLAYLIST, IntentType.PREVIOUS_PLAYLIST):
        name = spotify.play_next_playlist() if parsed.intent == IntentType.NEXT_PLAYLIST else spotify.play_previous_playlist()
        success = bool(name)
        msg = f"Playing {name}" if name else "Could not switch playlists."

    elif parsed.intent == IntentType.PLAY_SOMETHING_ELSE:
        success, msg = spotify.play_something_else()

    elif parsed.intent == IntentType.WHAT_IS_PLAYING:
        track = spotify.get_current_track()
        if track and track.title:
            msg = f"{track.title} by {track.artist}" if track.artist and track.artist != "Unknown" else track.title
            track_info = {"title": track.title, "artist": track.artist, "album": track.album, "uri": track.uri}
        else:
            msg = "Nothing is currently playing"

    elif parsed.intent == IntentType.TELL_SHUT_UP:
        target = parsed.query or "Pragnay"
        msg = f"Shut up {target}"

    elif parsed.intent == IntentType.HOW_ARE_YOU:
        msg = get_sassy_how_are_you_response(parsed.query)

    elif parsed.intent == IntentType.HELP:
        msg = get_capabilities_summary()

    elif parsed.intent == IntentType.OPEN_NOTEPAD:
        from src.desktop.desktop_controller import DesktopController
        dt = DesktopController()
        success = dt.launch_notepad()
        msg = "Opening Notepad" if success else "Failed to open notepad"

    elif parsed.intent == IntentType.TYPE_TEXT:
        from src.desktop.desktop_controller import DesktopController
        dt = DesktopController()
        success = dt.type_text(parsed.query or "")
        msg = f"Typed: {parsed.query}" if success else "Could not type into the active window."

    elif parsed.intent in (IntentType.START_NOTES, IntentType.STOP_NOTES):
        success = False
        msg = "Live discussion note-taking requires the Mini Alexa daemon running."

    elif parsed.intent in (IntentType.START_DICTATION, IntentType.STOP_DICTATION):
        success = False
        msg = "Dictation mode requires the Mini Alexa daemon running."

    elif parsed.intent == IntentType.FIND_ON_SCREEN:
        from PyQt6.QtCore import QCoreApplication
        from src.vision.screen_locator import ScreenLocator

        _app = QCoreApplication.instance()
        if _app is None:
            _app = QCoreApplication(["mini-alexa-cli"])
        loc = ScreenLocator().locate(parsed.query or command_text, bring_to_front=False)
        success = loc.found
        if success:
            msg = f"{loc.speech} ({loc.x}, {loc.y})"
        else:
            msg = loc.speech

    elif parsed.intent == IntentType.OPEN_CONTEXT_LINK or (
        parsed.intent == IntentType.READ_SCREEN and parsed.screen_mode in ("history", "motion")
    ):
        success = False
        msg = "Screen history, motion tracking, and link opening require the Mini Alexa daemon."

    elif parsed.intent in (IntentType.READ_SCREEN, IntentType.CHECK_LINK_SAFETY):
        from functools import partial

        from PyQt6.QtCore import QCoreApplication
        from src.desktop.system_controller import SystemController
        from src.vision.atspi_locator import AtspiTargetFinder
        from src.vision.screen_locator import KWinWindowProvider
        from src.vision.screen_reader import ScreenReader

        _app = QCoreApplication.instance() or QCoreApplication(["mini-alexa-cli"])
        provider = KWinWindowProvider()
        reader = ScreenReader(
            provider.list_windows,
            partial(AtspiTargetFinder()._collect_live_nodes, include_link_urls=True),
            context_sampler=provider.get_screen_context,
            desktop_size_provider=provider.get_desktop_size,
        )
        query = parsed.query or command_text
        if parsed.intent == IntentType.CHECK_LINK_SAFETY:
            if re.search(r"\b(?:clipboard|copied)\b", query, re.IGNORECASE):
                from src.core.web_targets import assess_url_safety, extract_first_url, peek_url_redirects
                from src.desktop.desktop_controller import DesktopController

                success, msg = DesktopController().read_clipboard_text()
                if success:
                    target = extract_first_url(msg) or msg
                    msg = assess_url_safety(target).summary()
                    if parsed.screen_mode == "redirects":
                        msg = f"{msg} {peek_url_redirects(target)}"
            else:
                success, msg = reader.check_link_safety(query, inspect_redirects=parsed.screen_mode == "redirects")
        elif parsed.screen_mode == "pointer":
            success, msg = reader.inspect_under_pointer(position_only=parser.normalize(query).startswith("where is "))
        elif parser.normalize(query) == "open google lens":
            success, msg = SystemController().open_in_chrome("https://lens.google.com/")
        else:
            from src.desktop.web_search import WebSearchClient

            success, msg = reader.answer_question(query, mode=parsed.screen_mode or "generic", web_search=WebSearchClient())

    elif parsed.intent == IntentType.OPEN_APP and parsed.query:
        from src.desktop.system_controller import SystemController
        if parsed.value and parsed.value > 1:
            from PyQt6.QtCore import QCoreApplication
            _app = QCoreApplication.instance() or QCoreApplication(["mini-alexa-cli"])
            success, msg, _ = SystemController().open_app_instances(parsed.query, count=parsed.value)
        else:
            success, msg = SystemController().open_app(parsed.query)

    elif parsed.intent == IntentType.SPLIT_WINDOWS and parsed.query:
        from PyQt6.QtCore import QCoreApplication
        from src.desktop.system_controller import SystemController
        side, _, app_part = parsed.query.partition(":")
        _app = QCoreApplication.instance() or QCoreApplication(["mini-alexa-cli"])
        success, msg = SystemController().split_windows_half(side, app_part or None)

    elif parsed.intent == IntentType.POWER_PROFILE:
        from src.desktop.system_controller import SystemController
        success, msg = SystemController().set_power_profile(parsed.query or "balanced")

    elif parsed.intent == IntentType.SYSTEM_STATUS:
        from src.desktop.system_telemetry import format_system_status_summary
        msg = format_system_status_summary()

    elif parsed.intent in (IntentType.CLIPBOARD_READ, IntentType.CLIPBOARD_SEARCH):
        from src.desktop.desktop_controller import DesktopController, format_clipboard_readout
        success, msg = DesktopController().read_clipboard_text()
        if success and parsed.intent == IntentType.CLIPBOARD_READ:
            msg = format_clipboard_readout(msg)
        elif success:
            from src.desktop.web_search import WebSearchClient
            success, msg = WebSearchClient().answer_clipboard_query(msg)

    elif parsed.intent == IntentType.OPEN_IN_CHROME:
        from src.desktop.system_controller import SystemController
        success, msg = SystemController().open_in_chrome(parsed.query or "")

    elif parsed.intent == IntentType.BROWSER_TAB and parsed.browser_tab:
        command = parsed.browser_tab
        if command.action == "close" and not command.guide:
            success, msg = False, "Closing a Chrome tab requires confirmation through the Mini Alexa daemon."
        else:
            from PyQt6.QtCore import QCoreApplication
            from src.desktop.browser_controller import BrowserTabController
            from src.desktop.desktop_controller import DesktopController
            from src.vision.screen_locator import ScreenLocator

            _app = QCoreApplication.instance() or QCoreApplication(["mini-alexa-cli"])
            result = BrowserTabController(ScreenLocator(), DesktopController()).execute(command)
            success, msg = result.ok, result.message
            if result.location:
                msg += f" ({result.location.x}, {result.location.y})"

    elif parsed.intent == IntentType.WEB_SEARCH:
        from src.desktop.web_search import WebSearchClient
        success, msg = WebSearchClient().answer_query(parsed.query or command_text)

    elif parsed.intent == IntentType.UNSUPPORTED_HARDWARE:
        success = False
        msg = "Direct fan speed control is unavailable. You can switch power profiles." if parsed.query == "fan" else "That hardware command is unavailable."

    elif parsed.intent == IntentType.SAVE_ROUTINE:
        trigger, _, chain = (parsed.query or "").partition("||")
        success, msg = memory.save_routine(trigger, chain)

    elif parsed.intent == IntentType.DELETE_ROUTINE:
        success, msg = memory.delete_routine(parsed.query or "")

    elif parsed.intent == IntentType.LIST_ROUTINES:
        names = ", ".join(routine.trigger for routine in memory.list_routines())
        msg = f"Saved routines: {names}." if names else "You have no saved routines yet."

    elif parsed.intent == IntentType.WINDOW_ACTION and parsed.query:
        action, _, app_part = parsed.query.partition(":")
        if action == "close":
            success = False
            msg = "Closing windows via CLI fallback requires the Mini Alexa daemon running."
        else:
            from PyQt6.QtCore import QCoreApplication
            from src.desktop.system_controller import SystemController
            _app = QCoreApplication.instance() or QCoreApplication(["mini-alexa-cli"])
            success, msg = SystemController().window_action(action, app_part or None)

    elif parsed.intent == IntentType.BRIGHTNESS_SET and parsed.value is not None:
        from src.desktop.system_controller import SystemController
        success, msg = SystemController().set_brightness_percent(parsed.value)

    elif parsed.intent == IntentType.BRIGHTNESS_UP:
        from src.desktop.system_controller import SystemController
        success, msg = SystemController().adjust_brightness(parsed.value or 10)

    elif parsed.intent == IntentType.BRIGHTNESS_DOWN:
        from src.desktop.system_controller import SystemController
        success, msg = SystemController().adjust_brightness(-(parsed.value or 10))

    elif parsed.intent == IntentType.NIGHT_LIGHT_TOGGLE:
        from src.desktop.system_controller import SystemController
        mode = parsed.query or "toggle"
        enable = True if mode == "on" else (False if mode == "off" else None)
        success, msg = SystemController().toggle_night_light(enable=enable)

    elif parsed.intent == IntentType.SYSTEM_VOLUME:
        from src.desktop.system_controller import SystemController
        success, msg = SystemController().system_volume(parsed.query or "status", parsed.value)

    elif parsed.intent == IntentType.MICROPHONE:
        from src.desktop.system_controller import SystemController
        success, msg = SystemController().microphone_mute(parsed.query or "status")

    elif parsed.intent == IntentType.RADIO_STATUS:
        from src.desktop.system_controller import SystemController
        state, msg = SystemController().radio_power(parsed.query or "")
        success = state is not None

    elif parsed.intent in (IntentType.RADIO_CONTROL, IntentType.WIFI_CONNECT, IntentType.BLUETOOTH_CONNECT):
        success = False
        msg = "Wi-Fi and Bluetooth changes require confirmation through the Mini Alexa daemon."

    elif parsed.intent == IntentType.BATTERY_STATUS:
        from src.desktop.system_controller import SystemController
        success, msg = SystemController().get_battery_status()

    elif parsed.intent == IntentType.SYSTEM_TIME:
        from src.desktop.system_controller import SystemController
        msg = SystemController.get_time_summary()

    elif parsed.intent == IntentType.LOCK_SCREEN:
        from src.desktop.system_controller import SystemController
        success, msg = SystemController().lock_screen()

    elif parsed.intent == IntentType.SCREENSHOT:
        from src.desktop.system_controller import SystemController
        success, msg = SystemController().take_screenshot()

    elif parsed.intent == IntentType.SCROLL:
        from src.desktop.desktop_controller import DesktopController
        direction = parsed.query or "down"
        success = DesktopController().scroll(direction, steps=parsed.value or 5)
        msg = f"Scrolled {direction}." if success else f"Could not scroll {direction}."

    elif parsed.intent in (IntentType.TIMER_SET, IntentType.TIMER_STATUS, IntentType.TIMER_CANCEL):
        msg = "Timers require the Mini Alexa daemon running."

    elif parsed.intent in (IntentType.REMINDER_SET, IntentType.REMINDER_LIST, IntentType.REMINDER_CANCEL):
        from src.desktop.reminder_manager import ReminderManager

        reminders = ReminderManager(memory)
        if parsed.intent == IntentType.REMINDER_SET:
            success, msg = reminders.schedule(parsed.query or "")
        elif parsed.intent == IntentType.REMINDER_LIST:
            success, msg = reminders.list_pending()
        else:
            success, msg = reminders.cancel(parsed.query or "")

    elif parsed.intent == IntentType.CLICK_ON_SCREEN:
        success = False
        msg = "Clicking UI elements requires the Mini Alexa daemon running."

    elif parsed.intent in (IntentType.MEET_CONTROL, IntentType.PASTE_COPIED):
        success = False
        msg = "Google Meet controls and clipboard paste require the Mini Alexa daemon."

    elif parsed.intent == IntentType.RUN_IN_TERMINAL:
        success = False
        msg = "Running commands inside a terminal requires the Mini Alexa daemon running."

    elif parsed.intent == IntentType.RECOGNIZE_SONG:
        success = False
        msg = "Song recognition requires the Mini Alexa daemon running."

    elif parsed.intent == IntentType.RECALL_HISTORY:
        success = False
        msg = "Spoken conversation history requires the Mini Alexa daemon running."

    elif parsed.intent in (IntentType.STOP_LISTENING, IntentType.START_LISTENING):
        success = False
        msg = "Wake-word listening control requires the Mini Alexa daemon running."

    elif parsed.intent in (IntentType.SPEAKER_LOCK_ON, IntentType.SPEAKER_LOCK_OFF):
        from src.voice.speaker_verifier import SpeakerVerificationError, SpeakerVerifier

        enabled = parsed.intent == IntentType.SPEAKER_LOCK_ON
        try:
            if enabled:
                SpeakerVerifier().prepare_lock()
            memory.set_fact("speaker lock", "on" if enabled else "off")
            msg = f"Speaker lock will be {'enabled' if enabled else 'disabled'} the next time the daemon starts."
        except SpeakerVerificationError as exc:
            success, msg = False, str(exc)

    else:
        return {
            "status": "error",
            "message": f"Command not recognized: {command_text}",
            "intent": parsed.intent.name,
            "track": None,
        }

    if spotify is not None:
        if not success and not msg.startswith(("Could not", "Failed")):
            msg = "The playback or volume command failed."
        if success and parsed.intent != IntentType.WHAT_IS_PLAYING:
            track = spotify.get_current_track()
            if track and track.title:
                track_info = {"title": track.title, "artist": track.artist, "album": track.album, "uri": track.uri}

    return {"status": "ok" if success else "error", "message": msg, "intent": parsed.intent.name, "track": track_info}


def format_command(args: List[str]) -> str:
    """Normalize CLI arguments into an Alexa natural command string."""
    if not args:
        return ""

    from src.core.intent_parser import extract_device_target

    raw = " ".join(args).strip()
    if extract_device_target(raw)[0] is not None:
        return raw

    first = args[0].lower()
    rest = " ".join(args[1:]).strip()

    # Direct keyword mappings
    if first in ("play", "p"):
        return f"play {rest}" if rest else "resume"
    if first in ("pause", "stop") and not rest:
        return "pause"
    if first in ("resume", "unpause"):
        return "resume"
    if first in ("next", "skip", "n") and not rest:
        return "next"
    if first in ("prev", "previous", "back") and not rest:
        return "previous"
    if first in ("current", "status", "now", "song", "playing", "info"):
        return "what song are you playing"
    if first in ("vol", "volume"):
        if not rest:
            return "what is the volume"
        if rest.startswith("+"):
            try:
                val = int(rest[1:])
                return f"volume up by {val}"
            except ValueError:
                return "volume up"
        if rest.startswith("-"):
            try:
                val = int(rest[1:])
                return f"volume down by {val}"
            except ValueError:
                return "volume down"
        if rest.lower() in ("up", "louder"):
            return "volume up"
        if rest.lower() in ("down", "quieter"):
            return "volume down"
        return f"set volume to {rest} percent"
    if first == "artist":
        return f"play songs by {rest}" if rest else "play"
    if first == "playlist":
        return f"play playlist {rest}" if rest else "play playlist"
    if first in ("random", "shuffle"):
        return f"play some {rest} music" if rest else "play some music"
    if first in ("notepad", "kwrite", "editor"):
        return "open notepad"
    if first == "type":
        return f"type {rest}"
    if first in ("brightness", "bright"):
        if rest.lower() in ("up", "higher", "+"):
            return "brightness up"
        if rest.lower() in ("down", "lower", "-"):
            return "brightness down"
        return f"set brightness to {rest}" if rest else "brightness"
    if first == "timer" and rest and rest.lower() != "status":
        return f"timer {rest}" if rest.startswith("for ") else f"timer for {rest}"
    if first == "battery":
        return "check battery"
    if first in ("time", "clock"):
        return "what time is it"
    if first == "screenshot":
        return "take a screenshot"
    if first == "lock":
        return "lock screen"

    return " ".join(args).strip()


def print_help() -> None:
    """Display playback and desktop command examples."""
    print(
        """\033[1;36mKestrel Desk Terminal Controller\033[0m
Control Spotify playback and search songs directly from the terminal.

\033[1;33mUSAGE:\033[0m
  kestrel <command> [arguments...]

\033[1;33mPLAYBACK COMMANDS:\033[0m
  \033[1;32mkestrel play <song>\033[0m           Search and play a song (e.g. \033[3m'kestrel play muskaane jhoothi hain'\033[0m)
  \033[1;32mkestrel artist <artist>\033[0m       Play top tracks of an artist (e.g. \033[3m'kestrel artist arijit singh'\033[0m)
  \033[1;32mkestrel playlist <name>\033[0m       Play a public or personal playlist
  \033[1;32mkestrel random [genre]\033[0m        Play random curated mix (hindi / english / auto)

\033[1;33mCONTROLS:\033[0m
  \033[1;32mkestrel pause\033[0m                 Pause playback
  \033[1;32mkestrel resume\033[0m                Resume playback
  \033[1;32mkestrel next\033[0m                  Skip to next track
  \033[1;32mkestrel prev\033[0m                  Go back to previous track
  \033[1;32mkestrel current\033[0m               Show currently playing song info
  \033[1;32mkestrel vol <0-100|+10|-10>\033[0m  Adjust or set volume level

\033[1;33mDESKTOP COMMANDS:\033[0m
  kestrel system volume
  kestrel set system volume to 45 percent
  kestrel mute microphone
  kestrel wi-fi status
  kestrel turn off wi-fi                 Confirm separately with 'kestrel yes'
  kestrel connect wi-fi to Home Office   Use a saved NetworkManager profile
  kestrel connect bluetooth Pixel Buds   Use a paired device
  kestrel read what I copied
  kestrel look up what I copied
  kestrel start taking notes
  kestrel stop taking notes
  kestrel open example.com in chrome
  kestrel "where is my mouse"
  kestrel "summarize my screen"
  kestrel "what did I have open before this"
  kestrel "open that link"
  kestrel "check redirects for https://bit.ly/example"
  kestrel "remind me tomorrow at 9 am to check the build"
  kestrel "what are my reminders"
  kestrel "open google meet"
  kestrel "listen to everyone again"
  kestrel switch to the YouTube tab in chrome
  kestrel where can I close my current Chrome tab
  kestrel list my tabs in chrome

\033[1;33mEXAMPLES:\033[0m
  kestrel play starboy
  kestrel koi gaana baja do
  kestrel vol 80
  kestrel current
"""
    )


def main(argv: Optional[List[str]] = None) -> int:
    """Main CLI entrypoint."""
    if argv is None:
        argv = sys.argv[1:]

    if not argv or argv[0] in ("-h", "--help", "help"):
        print_help()
        return 0

    command_text = format_command(argv)
    if not command_text:
        print_help()
        return 1

    # Try IPC communication first (active daemon)
    res = send_ipc_command(command_text)

    if res is None:
        from src.core.intent_parser import extract_device_target

        if argv[0].casefold() in {"pair", "link"} or extract_device_target(command_text)[0] is not None:
            print("Kestrel Link needs the running Kestrel Desk daemon.", file=sys.stderr)
            return 1
        res = execute_direct_fallback(command_text)

    status = res.get("status", "ok")
    msg = res.get("message", "")
    track = res.get("track")

    if status == "ok" and res.get("ok") is not False:
        print(f"\033[1;32m▶ {msg}\033[0m")
        if uri := res.get("pairing_uri"):
            import shutil
            import subprocess

            qrencode = shutil.which("qrencode")
            try:
                if qrencode:
                    subprocess.run([qrencode, "-t", "UTF8"], input=uri, text=True, check=True, timeout=5)
            except (OSError, subprocess.SubprocessError):
                pass
            print(uri)
            print("After scanning, run `kestrel pair pending` to review the request.")
        if res.get("confirmation_required"):
            print("Run `kestrel yes` to confirm or `kestrel cancel` to cancel.")
        if track and track.get("title"):
            title = track.get("title")
            artist = track.get("artist") or "Unknown Artist"
            album = track.get("album") or ""
            album_str = f" • {album}" if album else ""
            print(f"  \033[1;37m♫ {title}\033[0m \033[90mby {artist}{album_str}\033[0m")
        return 0
    else:
        print(f"\033[1;31m✖ {msg}\033[0m", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
