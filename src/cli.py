"""Terminal CLI for Mini Alexa Spotify Controller.

Allows controlling Spotify and playing songs directly from the terminal.
Communicates via UNIX domain socket IPC with the running Mini Alexa daemon,
with automatic fallback to direct Linux MPRIS 2.0 D-Bus control if the daemon is offline.
"""

from __future__ import annotations

import json
import os
import socket
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def get_ipc_socket_path() -> Path:
    """Resolve the UNIX socket path for Mini Alexa IPC."""
    uid = os.getuid()
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{uid}")
    if not os.path.exists(runtime_dir):
        runtime_dir = str(Path.home() / ".local" / "state")
    return Path(runtime_dir) / "mini-alexa" / "events.sock"


def send_ipc_command(command_text: str, timeout: float = 3.0) -> Optional[Dict[str, Any]]:
    """Send an execute command to the running daemon via UNIX domain socket.

    Returns the parsed response dictionary, or None if daemon socket is unavailable.
    """
    sock_path = get_ipc_socket_path()
    if not sock_path.exists():
        return None

    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(str(sock_path))
        f = s.makefile("r", encoding="utf-8")

        # Send command
        payload = {"command": "execute", "text": command_text}
        s.sendall((json.dumps(payload) + "\n").encode("utf-8"))

        # Read lines until we receive the execution response (identified by the 'status' key)
        while True:
            resp_line = f.readline()
            if not resp_line:
                break
            try:
                data = json.loads(resp_line.strip())
                if "status" in data:
                    s.close()
                    return data
            except json.JSONDecodeError:
                continue

        s.close()
    except (ConnectionRefusedError, FileNotFoundError, socket.timeout, OSError):
        return None
    return None


def execute_direct_fallback(command_text: str) -> Dict[str, Any]:
    """Execute command directly via SpotifyController without daemon."""
    from src.core.intent_parser import IntentParser, IntentType, get_sassy_how_are_you_response
    from src.media.spotify_controller import SpotifyController

    parser = IntentParser()
    parsed = parser.parse(command_text)
    spotify = SpotifyController()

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
    ):
        if not spotify.ensure_running():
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
        msg = f"Playing {name}" if name else f"Playing {resolved_lang} music"

    elif parsed.intent == IntentType.PLAY:
        spotify.play()
        msg = "Resuming Spotify"

    elif parsed.intent == IntentType.PAUSE:
        spotify.pause()
        msg = "Paused"

    elif parsed.intent == IntentType.NEXT:
        spotify.next()
        msg = "Next track"

    elif parsed.intent == IntentType.PREVIOUS:
        spotify.previous()
        msg = "Previous track"

    elif parsed.intent == IntentType.VOLUME_UP:
        step = parsed.value or 10
        spotify.volume_up(step)
        vol, _ = spotify.get_volume()
        msg = f"Volume {int(vol * 100)}%"

    elif parsed.intent == IntentType.VOLUME_DOWN:
        step = parsed.value or 10
        spotify.volume_down(step)
        vol, _ = spotify.get_volume()
        msg = f"Volume {int(vol * 100)}%"

    elif parsed.intent == IntentType.SET_VOLUME and parsed.value is not None:
        spotify.set_volume(parsed.value)
        msg = f"Volume {parsed.value}%"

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

    elif parsed.intent == IntentType.OPEN_NOTEPAD:
        from src.desktop.desktop_controller import DesktopController
        dt = DesktopController()
        success = dt.launch_notepad()
        msg = "Opening Notepad" if success else "Failed to open notepad"

    elif parsed.intent == IntentType.TYPE_TEXT:
        from src.desktop.desktop_controller import DesktopController
        dt = DesktopController()
        dt.type_text(parsed.query or "")
        msg = f"Typed: {parsed.query}"

    elif parsed.intent in (IntentType.START_DICTATION, IntentType.STOP_DICTATION):
        msg = "Dictation mode requires the Mini Alexa daemon running."

    elif parsed.intent == IntentType.FIND_ON_SCREEN:
        from PyQt6.QtCore import QCoreApplication
        from src.vision.screen_locator import ScreenLocator

        _app = QCoreApplication.instance()
        if _app is None:
            _app = QCoreApplication(["mini-alexa-cli"])
        loc = ScreenLocator().locate(parsed.query or command_text, bring_to_front=False)
        if loc.found:
            msg = f"{loc.speech} ({loc.x}, {loc.y})"
        else:
            msg = loc.speech

    elif parsed.intent == IntentType.OPEN_APP and parsed.query:
        from src.desktop.system_controller import SystemController
        if parsed.value and parsed.value > 1:
            _, msg = SystemController().open_app_instances(parsed.query, count=parsed.value)
        else:
            _, msg = SystemController().open_app(parsed.query)

    elif parsed.intent == IntentType.SPLIT_WINDOWS and parsed.query:
        from PyQt6.QtCore import QCoreApplication
        from src.desktop.system_controller import SystemController
        side, _, app_part = parsed.query.partition(":")
        _app = QCoreApplication.instance() or QCoreApplication(["mini-alexa-cli"])
        _, msg = SystemController().split_windows_half(side, app_part or None)

    elif parsed.intent == IntentType.POWER_PROFILE:
        from src.desktop.system_controller import SystemController
        _, msg = SystemController().set_power_profile(parsed.query or "balanced")

    elif parsed.intent == IntentType.SYSTEM_STATUS:
        from src.desktop.system_telemetry import format_system_status_summary
        msg = format_system_status_summary()

    elif parsed.intent == IntentType.WEB_SEARCH:
        from src.desktop.web_search import WebSearchClient
        _, msg = WebSearchClient().answer_query(parsed.query or command_text)

    elif parsed.intent == IntentType.UNSUPPORTED_HARDWARE:
        msg = parsed.query or "I cannot control that hardware setting safely."

    elif parsed.intent == IntentType.SAVE_ROUTINE:
        trigger, _, chain = (parsed.query or "").partition("::")
        if trigger.strip() and chain.strip():
            from src.core.memory_store import MemoryStore
            store = MemoryStore()
            try:
                store.save_routine(trigger.strip(), chain.strip())
            finally:
                store.close()
            msg = f"Saved routine '{trigger.strip()}'."
        else:
            msg = "Please specify a routine trigger and commands."

    elif parsed.intent == IntentType.DELETE_ROUTINE:
        trigger = (parsed.query or "").strip()
        if trigger:
            from src.core.memory_store import MemoryStore
            store = MemoryStore()
            try:
                deleted = store.delete_routine(trigger)
            finally:
                store.close()
            msg = f"Deleted routine '{trigger}'." if deleted else f"No routine named '{trigger}' found."
        else:
            msg = "Please specify a routine name to delete."

    elif parsed.intent == IntentType.LIST_ROUTINES:
        from src.core.memory_store import MemoryStore
        store = MemoryStore()
        try:
            routines = store.list_routines()
        finally:
            store.close()
        msg = (
            "Saved routines: " + ", ".join(r["trigger"] for r in routines)
            if routines
            else "No custom routines saved."
        )

    elif parsed.intent == IntentType.WINDOW_ACTION and parsed.query:
        action, _, app_part = parsed.query.partition(":")
        if action == "close":
            msg = "Closing windows via CLI fallback requires the Mini Alexa daemon running."
        else:
            from PyQt6.QtCore import QCoreApplication
            from src.desktop.system_controller import SystemController
            _app = QCoreApplication.instance() or QCoreApplication(["mini-alexa-cli"])
            _, msg = SystemController().window_action(action, app_part or None)

    elif parsed.intent == IntentType.BRIGHTNESS_SET and parsed.value is not None:
        from src.desktop.system_controller import SystemController
        _, msg = SystemController().set_brightness_percent(parsed.value)

    elif parsed.intent == IntentType.BRIGHTNESS_UP:
        from src.desktop.system_controller import SystemController
        _, msg = SystemController().adjust_brightness(parsed.value or 10)

    elif parsed.intent == IntentType.BRIGHTNESS_DOWN:
        from src.desktop.system_controller import SystemController
        _, msg = SystemController().adjust_brightness(-(parsed.value or 10))

    elif parsed.intent == IntentType.NIGHT_LIGHT_TOGGLE:
        from src.desktop.system_controller import SystemController
        mode = parsed.query or "toggle"
        enable = True if mode == "on" else (False if mode == "off" else None)
        _, msg = SystemController().toggle_night_light(enable=enable)

    elif parsed.intent == IntentType.BATTERY_STATUS:
        from src.desktop.system_controller import SystemController
        _, msg = SystemController().get_battery_status()

    elif parsed.intent == IntentType.SYSTEM_TIME:
        from src.desktop.system_controller import SystemController
        msg = SystemController.get_time_summary()

    elif parsed.intent == IntentType.LOCK_SCREEN:
        from src.desktop.system_controller import SystemController
        _, msg = SystemController().lock_screen()

    elif parsed.intent == IntentType.SCREENSHOT:
        from src.desktop.system_controller import SystemController
        _, msg = SystemController().take_screenshot()

    elif parsed.intent == IntentType.SCROLL:
        from src.desktop.desktop_controller import DesktopController
        direction = parsed.query or "down"
        ok = DesktopController().scroll(direction, steps=parsed.value or 5)
        msg = f"Scrolled {direction}." if ok else f"Could not scroll {direction}."

    elif parsed.intent in (IntentType.TIMER_SET, IntentType.TIMER_STATUS, IntentType.TIMER_CANCEL):
        msg = "Timers require the Mini Alexa daemon running."

    elif parsed.intent == IntentType.CLICK_ON_SCREEN:
        msg = "Clicking UI elements requires the Mini Alexa daemon running."

    elif parsed.intent == IntentType.RUN_IN_TERMINAL:
        msg = "Running commands inside a terminal requires the Mini Alexa daemon running."

    elif parsed.intent == IntentType.RECALL_HISTORY:
        msg = "Spoken conversation history requires the Mini Alexa daemon running."

    elif parsed.intent in (IntentType.STOP_LISTENING, IntentType.START_LISTENING):
        msg = "Wake-word listening control requires the Mini Alexa daemon running."

    else:
        return {
            "status": "error",
            "message": f"Command not recognized: {command_text}",
            "intent": parsed.intent.name,
            "track": None,
        }

    if parsed.intent in (
        IntentType.OPEN_NOTEPAD,
        IntentType.OPEN_APP,
        IntentType.TYPE_TEXT,
        IntentType.START_DICTATION,
        IntentType.STOP_DICTATION,
        IntentType.FIND_ON_SCREEN,
        IntentType.CLICK_ON_SCREEN,
        IntentType.SCROLL,
        IntentType.WINDOW_ACTION,
        IntentType.SPLIT_WINDOWS,
        IntentType.BRIGHTNESS_UP,
        IntentType.BRIGHTNESS_DOWN,
        IntentType.BRIGHTNESS_SET,
        IntentType.NIGHT_LIGHT_TOGGLE,
        IntentType.BATTERY_STATUS,
        IntentType.SYSTEM_TIME,
        IntentType.SYSTEM_STATUS,
        IntentType.WEB_SEARCH,
        IntentType.POWER_PROFILE,
        IntentType.UNSUPPORTED_HARDWARE,
        IntentType.SAVE_ROUTINE,
        IntentType.DELETE_ROUTINE,
        IntentType.LIST_ROUTINES,
        IntentType.RUN_IN_TERMINAL,
        IntentType.RECALL_HISTORY,
        IntentType.STOP_LISTENING,
        IntentType.START_LISTENING,
        IntentType.LOCK_SCREEN,
        IntentType.SCREENSHOT,
        IntentType.TIMER_SET,
        IntentType.TIMER_STATUS,
        IntentType.TIMER_CANCEL,
        IntentType.TELL_SHUT_UP,
        IntentType.HOW_ARE_YOU,
    ):
        return {"status": "ok", "message": msg, "intent": parsed.intent.name, "track": None}

    curr = spotify.get_current_track()
    if curr and curr.title:
        track_info = {"title": curr.title, "artist": curr.artist, "album": curr.album, "uri": curr.uri}

    return {"status": "ok", "message": msg, "intent": parsed.intent.name, "track": track_info}


def format_command(args: List[str]) -> str:
    """Normalize CLI arguments into an Alexa natural command string."""
    if not args:
        return ""

    first = args[0].lower()
    rest = " ".join(args[1:]).strip()

    # Direct keyword mappings
    if first in ("play", "p"):
        return f"play {rest}" if rest else "resume"
    if first in ("pause", "stop"):
        return "pause"
    if first in ("resume", "unpause"):
        return "resume"
    if first in ("next", "skip", "n"):
        return "next"
    if first in ("prev", "previous", "back"):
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
    if first == "timer" and rest:
        return f"timer {rest}" if rest.startswith("for ") else f"timer for {rest}"
    if first == "battery":
        return "check battery"
    if first in ("time", "clock"):
        return "what time is it"
    if first == "screenshot":
        return "take a screenshot"
    if first == "lock":
        return "lock screen"

    # Default: if full arguments are e.g. "alexa muskaane jhoothi hain" or Hindi phrase
    full = " ".join(args).strip()
    return full


def print_help() -> None:
    """Display modern CLI help."""
    print(
        """\033[1;36mAlexa Spotify Terminal Controller\033[0m
Control Spotify playback and search songs directly from the terminal.

\033[1;33mUSAGE:\033[0m
  alexa <command> [arguments...]
  alexa <song name>

\033[1;33mPLAYBACK COMMANDS:\033[0m
  \033[1;32malexa play <song>\033[0m           Search and play a song (e.g. \033[3m'alexa play muskaane jhoothi hain'\033[0m)
  \033[1;32malexa <song name>\033[0m           Direct song search shortcut without 'play'
  \033[1;32malexa artist <artist>\033[0m       Play top tracks of an artist (e.g. \033[3m'alexa artist arijit singh'\033[0m)
  \033[1;32malexa playlist <name>\033[0m       Play a public or personal playlist
  \033[1;32malexa random [genre]\033[0m        Play random curated mix (hindi / english / auto)

\033[1;33mCONTROLS:\033[0m
  \033[1;32malexa pause\033[0m                 Pause playback
  \033[1;32malexa resume\033[0m                Resume playback
  \033[1;32malexa next\033[0m                  Skip to next track
  \033[1;32malexa prev\033[0m                  Go back to previous track
  \033[1;32malexa current\033[0m               Show currently playing song info
  \033[1;32malexa vol <0-100|+10|-10>\033[0m  Adjust or set volume level

\033[1;33mEXAMPLES:\033[0m
  alexa play starboy
  alexa muskaane jhoothi hain
  alexa koi gaana baja do
  alexa vol 80
  alexa current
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
        # Fallback to direct SpotifyController
        res = execute_direct_fallback(command_text)

    status = res.get("status", "ok")
    msg = res.get("message", "")
    track = res.get("track")

    if status == "ok":
        print(f"\033[1;32m▶ {msg}\033[0m")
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
