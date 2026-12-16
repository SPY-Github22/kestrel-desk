"""Spotify and System Audio Controller for Mini Alexa Lockscreen.

Controls Spotify playback via the Linux MPRIS 2.0 D-Bus interface
and controls audio volume/mute via PipeWire (wpctl).
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

MPRIS_BUS_NAME = "org.mpris.MediaPlayer2.spotify"
MPRIS_OBJECT_PATH = "/org/mpris/MediaPlayer2"
MPRIS_PLAYER_INTERFACE = "org.mpris.MediaPlayer2.Player"
DBUS_PROPERTIES_INTERFACE = "org.freedesktop.DBus.Properties"


@dataclass
class TrackInfo:
    """Represents metadata of the currently active track."""

    title: str
    artist: str
    album: str
    uri: str
    track_id: str


class SpotifyController:
    """Controls Spotify playback over MPRIS D-Bus and manages audio volume."""

    def __init__(
        self,
        dbus_bus: Any = None,
        spotify_client_id: Optional[str] = None,
        spotify_client_secret: Optional[str] = None,
    ) -> None:
        """Initialize SpotifyController with optional injected D-Bus or credentials."""
        self._bus = dbus_bus
        self.client_id = spotify_client_id or os.getenv("SPOTIFY_CLIENT_ID")
        self.client_secret = spotify_client_secret or os.getenv("SPOTIFY_CLIENT_SECRET")
        self._access_token: Optional[str] = None
        self.my_playlists: Dict[str, str] = {}
        self._current_playlist_index: int = -1
        self._playlist_first_track_cache: Dict[str, str] = {}
        self._playlist_tracks_cache: Dict[str, List[str]] = {}
        self._active_playlist_tracks: List[str] = []
        self._active_playlist_index: int = 0
        self._current_context_type: Optional[str] = None
        self._current_context_name: Optional[str] = None
        self._watcher_running: bool = False
        self._watcher_thread: Optional[threading.Thread] = None
        self._last_observed_pos: int = 0
        self._last_observed_track: Optional[str] = None

        # Load credentials and personal playlists from config.json
        cfg_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "config.json",
        )
        if os.path.exists(cfg_path):
            try:
                with open(cfg_path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                    self.client_id = self.client_id or cfg.get("spotify_client_id")
                    self.client_secret = self.client_secret or cfg.get("spotify_client_secret")
                    raw_playlists = cfg.get("my_playlists", {})
                    if isinstance(raw_playlists, dict):
                        self.my_playlists = {
                            str(k).lower().strip(): str(v).strip()
                            for k, v in raw_playlists.items()
                        }
            except Exception as exc:
                logger.debug("Failed to read config.json: %s", exc)

    def _get_bus(self) -> Any:
        """Lazily initialize and return the D-Bus session bus."""
        if self._bus is None:
            import dbus

            self._bus = dbus.SessionBus()
        return self._bus

    def is_running(self) -> bool:
        """Check if the Spotify desktop application is currently running on D-Bus."""
        try:
            bus = self._get_bus()
            return MPRIS_BUS_NAME in bus.list_names()
        except Exception as exc:
            logger.debug("Failed to query D-Bus bus names: %s", exc)
            return False

    def launch_spotify(self) -> bool:
        """Attempt to launch the Spotify desktop client in the background."""
        try:
            subprocess.Popen(
                ["spotify"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True
        except Exception as exc:
            logger.error("Failed to launch Spotify executable: %s", exc)
            return False

    def ensure_running(self, timeout_sec: float = 12.0) -> bool:
        """Ensure Spotify is running, launching it if necessary and waiting for D-Bus."""
        if self.is_running():
            return True

        logger.info("Spotify client is not running. Launching Spotify in background...")
        if not self.launch_spotify():
            return False

        start_time = time.monotonic()
        while (time.monotonic() - start_time) < timeout_sec:
            time.sleep(0.2)
            if self.is_running():
                logger.info("Spotify client launched and connected on D-Bus.")
                time.sleep(0.5)
                self.minimize_window_async(delay_sec=1.0)
                return True

        logger.warning("Timed out waiting for Spotify to appear on D-Bus.")
        return False

    def minimize_window(self) -> bool:
        """Minimize Spotify desktop window via KWin scripting on Wayland or D-Bus."""
        try:
            import os
            import tempfile
            script = """
            var clients = workspace.windowList();
            for (var i = 0; i < clients.length; i++) {
                var c = clients[i];
                if ((c.desktopFileName && c.desktopFileName.indexOf("spotify") !== -1) ||
                    (c.caption && c.caption.toLowerCase().indexOf("spotify") !== -1)) {
                    c.minimized = true;
                }
            }
            """
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
                f.write(script)
                f.flush()
                script_path = f.name

            load_res = subprocess.run(
                ["qdbus", "org.kde.KWin", "/Scripting", "loadScript", script_path, "spotify_minimizer"],
                capture_output=True,
                text=True,
                check=False,
            )
            script_id = load_res.stdout.strip()
            if script_id:
                subprocess.run(
                    ["qdbus", "org.kde.KWin", f"/Scripting/Script{script_id}", "run"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                time.sleep(0.1)
                subprocess.run(
                    ["qdbus", "org.kde.KWin", "/Scripting", "unloadScript", "spotify_minimizer"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
            try:
                os.unlink(script_path)
            except OSError:
                pass
            return True
        except Exception as exc:
            logger.debug("Failed to minimize Spotify window: %s", exc)
            return False

    def minimize_window_async(self, delay_sec: float = 0.8) -> None:
        """Schedule Spotify window minimization in background after delay_sec."""
        def _runner():
            time.sleep(delay_sec)
            self.minimize_window()

        threading.Thread(target=_runner, daemon=True).start()

    def _get_player_interface(self) -> Any:
        """Get the MPRIS Player interface proxy object."""
        import dbus

        bus = self._get_bus()
        spotify_obj = bus.get_object(MPRIS_BUS_NAME, MPRIS_OBJECT_PATH)
        return dbus.Interface(spotify_obj, MPRIS_PLAYER_INTERFACE)

    def _get_properties_interface(self) -> Any:
        """Get the D-Bus Properties interface proxy object."""
        import dbus

        bus = self._get_bus()
        spotify_obj = bus.get_object(MPRIS_BUS_NAME, MPRIS_OBJECT_PATH)
        return dbus.Interface(spotify_obj, DBUS_PROPERTIES_INTERFACE)

    def has_api_credentials(self) -> bool:
        """Check whether Spotify Web API credentials are configured."""
        return bool(self.client_id and self.client_secret)

    def play(self) -> bool:
        """Start or resume playback."""
        if not self.ensure_running():
            return False
        try:
            status = self.get_playback_status()
            player = self._get_player_interface()
            if status != "Playing":
                player.PlayPause()
                time.sleep(0.3)
                if self.get_playback_status() != "Playing":
                    player.Play()
            return True
        except Exception as exc:
            logger.error("Error executing Play: %s", exc)
            return False

    def pause(self) -> bool:
        """Pause playback."""
        if not self.is_running():
            return True
        try:
            status = self.get_playback_status()
            player = self._get_player_interface()
            if status == "Playing":
                player.PlayPause()
                time.sleep(0.2)
                if self.get_playback_status() == "Playing":
                    player.Pause()
            else:
                player.Pause()
            return True
        except Exception as exc:
            logger.error("Error executing Pause: %s", exc)
            return False

    def play_pause(self) -> bool:
        """Toggle play/pause state."""
        if not self.ensure_running():
            return False
        try:
            player = self._get_player_interface()
            player.PlayPause()
            return True
        except Exception as exc:
            logger.error("Error executing PlayPause: %s", exc)
            return False

    def _advance_mpris_next(self) -> bool:
        """Call native MPRIS Next() method."""
        try:
            player = self._get_player_interface()
            player.Next()
            return True
        except Exception as exc:
            logger.error("Error executing MPRIS Next: %s", exc)
            return False

    def next(self) -> bool:
        """Skip to the next track.

        If the playlist has only 1 song, or reached the end of queue, or Spotify fails
        to advance, automatically smart skips to the next track in the playlist or rotates
        to a fresh playlist/song.
        """
        if not self.ensure_running():
            return False
        try:
            track_before = self.get_current_track()
            before_id = (track_before.uri or track_before.title) if track_before else None

            # First, attempt native MPRIS Next()
            self._advance_mpris_next()
            time.sleep(0.35)

            track_after = self.get_current_track()
            after_id = (track_after.uri or track_after.title) if track_after else None

            # If track successfully changed natively, update playlist index if applicable
            if before_id != after_id and after_id is not None:
                if self._active_playlist_tracks and track_after and track_after.uri:
                    for i, t in enumerate(self._active_playlist_tracks):
                        if track_after.uri in t or t in track_after.uri:
                            self._active_playlist_index = i
                            break
                return True

            # If track did not advance (e.g. 1-song playlist, single track queue, or end of queue)
            logger.info("Track did not advance after native Next (before=%s, after=%s)", before_id, after_id)

            # Case A: We are in a multi-track playlist and have more tracks
            if self._active_playlist_tracks and len(self._active_playlist_tracks) > 1:
                self._active_playlist_index = (self._active_playlist_index + 1) % len(self._active_playlist_tracks)
                next_uri = self._active_playlist_tracks[self._active_playlist_index]
                logger.info("Advancing in active playlist to index %d: %s", self._active_playlist_index, next_uri)
                self.open_uri(next_uri)
                time.sleep(0.3)
                if self.get_playback_status() != "Playing":
                    self.play()
                return True

            # Case B: Playlist has only 1 song or is a single-track session -> Smart Skip to fresh mix!
            if before_id is not None and before_id == after_id:
                logger.info("Active playlist has only 1 song or queue ended. Triggering smart skip to fresh music...")
                self.play_something_else()
                return True

            return True
        except Exception as exc:
            logger.error("Error executing Next: %s", exc)
            return False

    def previous(self) -> bool:
        """Skip to the previous track."""
        if not self.ensure_running():
            return False
        try:
            player = self._get_player_interface()
            track_before = self.get_current_track()
            before_id = (track_before.uri or track_before.title) if track_before else None

            player.Previous()
            time.sleep(0.35)

            track_after = self.get_current_track()
            after_id = (track_after.uri or track_after.title) if track_after else None

            if before_id != after_id and after_id is not None:
                if self._active_playlist_tracks and track_after and track_after.uri:
                    for i, t in enumerate(self._active_playlist_tracks):
                        if track_after.uri in t or t in track_after.uri:
                            self._active_playlist_index = i
                            break
                return True

            # If native Previous didn't change track and we have active playlist tracks
            if self._active_playlist_tracks and len(self._active_playlist_tracks) > 1:
                self._active_playlist_index = (self._active_playlist_index - 1) % len(self._active_playlist_tracks)
                prev_uri = self._active_playlist_tracks[self._active_playlist_index]
                logger.info("Going back in active playlist to index %d: %s", self._active_playlist_index, prev_uri)
                self.open_uri(prev_uri)
                time.sleep(0.3)
                if self.get_playback_status() != "Playing":
                    self.play()
                return True

            return True
        except Exception as exc:
            logger.error("Error executing Previous: %s", exc)
            return False

    def stop(self) -> bool:
        """Stop playback."""
        if not self.is_running():
            return True
        try:
            player = self._get_player_interface()
            player.Stop()
            return True
        except Exception as exc:
            logger.error("Error executing Stop: %s", exc)
            return False

    def start_playback_watcher(self) -> None:
        """Start the background thread that auto-advances active playlist/artist queue when a track ends."""
        if self._watcher_running:
            return
        self._watcher_running = True
        self._watcher_thread = threading.Thread(
            target=self._playback_watcher_loop,
            name="SpotifyPlaybackWatcher",
            daemon=True,
        )
        self._watcher_thread.start()
        logger.info("Spotify playback auto-advance watcher started.")

    def stop_playback_watcher(self) -> None:
        """Stop the background auto-advance watcher."""
        self._watcher_running = False
        if self._watcher_thread and self._watcher_thread.is_alive():
            self._watcher_thread.join(timeout=1.5)
        self._watcher_thread = None
        logger.info("Spotify playback auto-advance watcher stopped.")

    def _playback_watcher_loop(self) -> None:
        """Continuously monitor active playlist playback and auto-advance when a track ends."""
        while self._watcher_running:
            time.sleep(1.0)
            try:
                if not self._active_playlist_tracks or len(self._active_playlist_tracks) <= 1:
                    continue

                if not self.is_running() or self.get_playback_status() != "Playing":
                    continue

                props = self._get_properties_interface()
                meta = props.Get(MPRIS_PLAYER_INTERFACE, "Metadata")
                pos = int(props.Get(MPRIS_PLAYER_INTERFACE, "Position"))
                length = int(meta.get("mpris:length", 0))
                track_id = str(meta.get("mpris:trackid", ""))

                if length <= 0:
                    continue

                # Condition 1: Track is within 1.5 seconds of the end
                near_end = pos >= (length - 1500000)

                # Condition 2: Loop wraparound - was near end on previous check, now jumped back to start
                loop_wrapped = (
                    bool(self._last_observed_track)
                    and self._last_observed_track == track_id
                    and self._last_observed_pos >= (length - 4000000)
                    and pos < 3000000
                )

                if near_end or loop_wrapped:
                    title = meta.get("xesam:title", "Unknown")
                    logger.info(
                        "Track '%s' reached end (near_end=%s, loop_wrapped=%s). Advancing active playlist queue...",
                        title, near_end, loop_wrapped,
                    )
                    self.next()
                    self._last_observed_pos = 0
                    self._last_observed_track = None
                    time.sleep(1.5)
                else:
                    self._last_observed_pos = pos
                    self._last_observed_track = track_id
            except Exception as exc:
                logger.debug("Playback watcher iteration check exception: %s", exc)

    def open_uri(self, uri: str) -> bool:
        """Open a Spotify URI (track, album, playlist, or search)."""
        if not self.ensure_running():
            return False
        try:
            player = self._get_player_interface()
            player.OpenUri(uri)
            return True
        except Exception as exc:
            logger.error("Error opening URI '%s': %s", uri, exc)
            return False

    def get_playback_status(self) -> str:
        """Return the current playback status: 'Playing', 'Paused', 'Stopped', or 'Not Running'."""
        if not self.is_running():
            return "Not Running"
        try:
            props = self._get_properties_interface()
            status = props.Get(MPRIS_PLAYER_INTERFACE, "PlaybackStatus")
            return str(status)
        except Exception as exc:
            logger.error("Error getting PlaybackStatus: %s", exc)
            return "Unknown"

    def get_current_track(self) -> Optional[TrackInfo]:
        """Fetch current track metadata from Spotify or active media player."""
        if self.is_running():
            try:
                props = self._get_properties_interface()
                metadata = props.Get(MPRIS_PLAYER_INTERFACE, "Metadata")
                title = str(metadata.get("xesam:title", "")).strip()
                if title and title != "Unknown":
                    artists = metadata.get("xesam:artist", ["Unknown"])
                    artist_str = ", ".join(str(a) for a in artists) if isinstance(artists, (list, tuple)) else str(artists)
                    return TrackInfo(
                        title=title,
                        artist=artist_str,
                        album=str(metadata.get("xesam:album", "Unknown")),
                        uri=str(metadata.get("xesam:url", "")),
                        track_id=str(metadata.get("mpris:trackid", "")),
                    )
            except Exception as exc:
                logger.error("Error reading track metadata: %s", exc)

        # Fallback to active browser/video player if Spotify has no track or is not running
        player_bus_name = self.find_active_video_player()
        if player_bus_name:
            try:
                import dbus
                bus = self._get_bus()
                player_obj = bus.get_object(player_bus_name, MPRIS_OBJECT_PATH)
                props = dbus.Interface(player_obj, DBUS_PROPERTIES_INTERFACE)
                metadata = props.Get(MPRIS_PLAYER_INTERFACE, "Metadata")
                title = str(metadata.get("xesam:title", "")).strip()
                if title and title != "Unknown":
                    artists = metadata.get("xesam:artist", ["Unknown"])
                    artist_str = ", ".join(str(a) for a in artists) if isinstance(artists, (list, tuple)) else str(artists)
                    return TrackInfo(
                        title=title,
                        artist=artist_str,
                        album=str(metadata.get("xesam:album", "Unknown")),
                        uri=str(metadata.get("xesam:url", "")),
                        track_id=str(metadata.get("mpris:trackid", "")),
                    )
            except Exception as exc:
                logger.debug("Error reading fallback player track metadata: %s", exc)

        return None

    # -------------------------------------------------------------------------
    # Audio Volume & Mute Controls (PipeWire wpctl)
    # -------------------------------------------------------------------------

    def get_volume(self) -> Tuple[float, bool]:
        """Get default audio sink volume (0.0 to 1.0+) and mute status.

        Returns (volume_float, is_muted).
        """
        try:
            res = subprocess.run(
                ["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"],
                capture_output=True,
                text=True,
                check=True,
            )
            # Example output: "Volume: 0.65" or "Volume: 0.65 [MUTED]"
            output = res.stdout.strip()
            is_muted = "[MUTED]" in output
            parts = output.split()
            vol = 0.0
            if len(parts) >= 2:
                vol = float(parts[1])
            return vol, is_muted
        except Exception as exc:
            logger.error("Failed to query volume via wpctl: %s", exc)
            return 0.0, False

    def volume_up(self, step_percent: int = 5) -> bool:
        """Increase volume by step_percent (default 5%)."""
        try:
            subprocess.run(
                ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", f"{step_percent}%+"],
                check=True,
                capture_output=True,
            )
            return True
        except Exception as exc:
            logger.error("Failed to increase volume: %s", exc)
            return False

    def volume_down(self, step_percent: int = 5) -> bool:
        """Decrease volume by step_percent (default 5%)."""
        try:
            subprocess.run(
                ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{step_percent}%-"],
                check=True,
                capture_output=True,
            )
            return True
        except Exception as exc:
            logger.error("Failed to decrease volume: %s", exc)
            return False

    def set_volume(self, percent: int) -> bool:
        """Set volume to specific percentage (0 to 100)."""
        clamped = max(0, min(100, percent))
        volume_float = clamped / 100.0
        try:
            subprocess.run(
                ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{volume_float:.2f}"],
                check=True,
                capture_output=True,
            )
            return True
        except Exception as exc:
            logger.error("Failed to set volume to %d%%: %s", clamped, exc)
            return False

    def set_mute(self, mute: bool) -> bool:
        """Mute (True) or unmute (False) default audio sink."""
        arg = "1" if mute else "0"
        try:
            subprocess.run(
                ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", arg],
                check=True,
                capture_output=True,
            )
            return True
        except Exception as exc:
            logger.error("Failed to set mute=%s: %s", mute, exc)
            return False

    def toggle_mute(self) -> bool:
        """Toggle mute status on default audio sink."""
        try:
            subprocess.run(
                ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"],
                check=True,
                capture_output=True,
            )
            return True
        except Exception as exc:
            logger.error("Failed to toggle mute: %s", exc)
            return False

    # -------------------------------------------------------------------------
    # Song Search & Resolution
    # -------------------------------------------------------------------------

    def _fetch_spotify_token(self) -> Optional[str]:
        """Fetch Client Credentials access token from Spotify Web API."""
        if not self.client_id or not self.client_secret:
            return None
        url = "https://accounts.spotify.com/api/token"
        auth_header = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        data = urllib.parse.urlencode({"grant_type": "client_credentials"}).encode()
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "Authorization": f"Basic {auth_header}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as response:
                payload = json.loads(response.read().decode())
                self._access_token = payload.get("access_token")
                return self._access_token
        except Exception as exc:
            logger.error("Failed to fetch Spotify token: %s", exc)
            return None

    def _resolve_public_track_uri(self, query: str) -> Optional[str]:
        """Resolve a track name, lyric, or topic to a Spotify track URI without requiring API keys."""
        url = "https://lite.duckduckgo.com/lite/"

        # 1. Direct Spotify track or playlist search
        data = urllib.parse.urlencode({"q": f"spotify track {query}"}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                import re

                html = r.read().decode("utf-8", errors="ignore")
                matches = re.findall(r"open\.spotify\.com/track/([a-zA-Z0-9]{22})", html)
                if matches:
                    return f"spotify:track:{matches[0]}"

                # If no direct track, check if a themed playlist matching the query was found
                # (Ignore generic algorithmic/regional chart playlists that appear on search sidebars)
                playlist_matches = re.findall(r"open\.spotify\.com/playlist/([a-zA-Z0-9]{22})", html)
                if playlist_matches:
                    generic_charts = {"37i9dQZEVXbLZ52XmnySJg", "37i9dQZEVXbMDoHDwVN2tF", "37i9dQZF1DXcBWIGoYBM5M"}
                    candidates = [p for p in playlist_matches if p not in generic_charts]
                    if candidates:
                        first_track = self.get_playlist_first_track(f"spotify:playlist:{candidates[0]}")
                        if first_track:
                            return first_track
        except Exception as exc:
            logger.debug("Public track resolver error for '%s': %s", query, exc)

        # 2. Lyrics search fallback (for lyric snippets like 'a little bit tired of life')
        data_lyrics = urllib.parse.urlencode({"q": f"lyrics {query} song"}).encode("utf-8")
        req_lyrics = urllib.request.Request(
            url,
            data=data_lyrics,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        try:
            with urllib.request.urlopen(req_lyrics, timeout=5) as r:
                html_lyrics = r.read().decode("utf-8", errors="ignore")
                genius_matches = re.findall(r"genius\.com/([a-zA-Z0-9\-]+)-lyrics", html_lyrics)
                if genius_matches:
                    resolved_title = genius_matches[0].replace("-", " ")
                    # Query Spotify directly for the title resolved from lyrics
                    resolved_uri = self._resolve_public_track_uri(resolved_title)
                    if resolved_uri:
                        return resolved_uri
        except Exception as exc:
            logger.debug("Lyrics resolver fallback error for '%s': %s", query, exc)

        return None

    def resolve_track_uri(self, query: str) -> Optional[str]:
        """Search Spotify for the given track query and return the track URI."""
        # 1. Attempt official API resolution if credentials exist
        if self.client_id and self.client_secret:
            token = self._access_token or self._fetch_spotify_token()
            if token:
                encoded_query = urllib.parse.quote(query)
                url = f"https://api.spotify.com/v1/search?q={encoded_query}&type=track&limit=1"
                req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
                try:
                    with urllib.request.urlopen(req, timeout=5) as response:
                        result = json.loads(response.read().decode())
                        items = result.get("tracks", {}).get("items", [])
                        if items:
                            return str(items[0]["uri"])
                except Exception as exc:
                    logger.debug("Error searching Spotify track via API '%s': %s", query, exc)

        # 2. Universal zero-credential public track resolver
        return self._resolve_public_track_uri(query)

    def search_and_play(self, query: str) -> bool:
        """Resolve a track query and trigger playback on Spotify."""
        if not query.strip():
            return False

        if not self.ensure_running():
            return False

        # Attempt exact API resolution if credentials exist
        self._current_context_type = "track"
        self._current_context_name = query
        track_uri = self.resolve_track_uri(query)
        if track_uri:
            logger.info("Resolved track '%s' -> %s", query, track_uri)
            self._active_playlist_tracks = [track_uri]
            self._active_playlist_index = 0
            res = self.open_uri(track_uri)
            time.sleep(0.4)
            if self.get_playback_status() != "Playing":
                self.play()
            self.minimize_window_async(delay_sec=0.8)
            return res

        # Fallback: Open search URI directly in Spotify client and trigger playback
        logger.info("Opening search in Spotify client for: '%s'", query)
        fallback_uri = f"spotify:search:{urllib.parse.quote(query)}"
        self.open_uri(fallback_uri)
        time.sleep(0.4)
        self.play()
        self.minimize_window_async(delay_sec=0.8)
        return True

    # -------------------------------------------------------------------------
    # Playlist Search & Resolution
    # -------------------------------------------------------------------------

    @staticmethod
    def _normalize_playlist_uri(val: str) -> str:
        """Convert a playlist/artist URL or alphanumeric ID into a standard spotify: URI."""
        import re

        val = val.strip()
        if val.startswith("spotify:playlist:") or val.startswith("spotify:artist:"):
            return val
        match_artist = re.search(r"open\.spotify\.com/artist/([a-zA-Z0-9]{22})", val)
        if match_artist:
            return f"spotify:artist:{match_artist.group(1)}"
        match = re.search(r"open\.spotify\.com/playlist/([a-zA-Z0-9]{22})", val)
        if match:
            return f"spotify:playlist:{match.group(1)}"
        if len(val) == 22 and val.isalnum():
            return f"spotify:playlist:{val}"
        return val

    def _resolve_public_playlist_uri(self, query: str) -> Optional[str]:
        """Resolve a playlist name or topic to a Spotify playlist URI via DuckDuckGo Lite without API keys."""
        import re

        url = "https://lite.duckduckgo.com/lite/"
        data = urllib.parse.urlencode({"q": f"spotify playlist {query}"}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                html = r.read().decode("utf-8", errors="ignore")
                matches = re.findall(r"open\.spotify\.com/playlist/([a-zA-Z0-9]{22})", html)
                if matches:
                    return f"spotify:playlist:{matches[0]}"
        except Exception as exc:
            logger.debug("Public playlist resolver error for '%s': %s", query, exc)
        return None

    def resolve_playlist_uri(self, query: str) -> Optional[str]:
        """Search Spotify or personal registry for the given playlist and return the playlist URI."""
        query_clean = query.strip()
        query_lower = query_clean.lower()

        # Special case: random choice among personal playlists in config.json
        if query_lower in ("random_personal", "my_playlists", "any_personal"):
            import random

            if self.my_playlists:
                chosen_key = random.choice(list(self.my_playlists.keys()))
                return self._normalize_playlist_uri(self.my_playlists[chosen_key])
            else:
                _, uri = random.choice(self.ENGLISH_RANDOM_POOLS)
                return uri

        # 1. Check personal playlist mapping from config.json (exact or substring)
        if self.my_playlists:
            if query_lower in self.my_playlists and self.my_playlists[query_lower]:
                return self._normalize_playlist_uri(self.my_playlists[query_lower])
            for name, uri in self.my_playlists.items():
                if uri and (name in query_lower or query_lower in name):
                    return self._normalize_playlist_uri(uri)

        # 1b. Check special personal keywords (e.g. "recents" or "recent")
        if query_lower in ("recents", "recent", "recently played"):
            return "spotify:playlist:3Ws34tl1cAEPOcMRs6r4JL"

        # 2. Attempt official API resolution if credentials exist
        if self.client_id and self.client_secret:
            token = self._access_token or self._fetch_spotify_token()
            if token:
                encoded_query = urllib.parse.quote(query_clean)
                url = f"https://api.spotify.com/v1/search?q={encoded_query}&type=playlist&limit=1"
                req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
                try:
                    with urllib.request.urlopen(req, timeout=5) as response:
                        result = json.loads(response.read().decode())
                        items = result.get("playlists", {}).get("items", [])
                        if items and items[0].get("uri"):
                            return str(items[0]["uri"])
                except Exception as exc:
                    logger.debug("Error searching Spotify playlist via API '%s': %s", query, exc)

        # 3. Universal zero-credential public playlist resolver
        return self._resolve_public_playlist_uri(query_clean)

    def get_playlist_tracks(self, playlist_uri: str) -> List[str]:
        """Fetch all track URIs from a public or personal Spotify playlist or artist.

        Extracts ordered track list using cached results or scrapes via Spotify embed / HTML.
        """
        norm_uri = self._normalize_playlist_uri(playlist_uri)
        if norm_uri in self._playlist_tracks_cache and self._playlist_tracks_cache[norm_uri]:
            return list(self._playlist_tracks_cache[norm_uri])

        if norm_uri in self._playlist_first_track_cache:
            tracks = [self._playlist_first_track_cache[norm_uri]]
            self._playlist_tracks_cache[norm_uri] = tracks
            return tracks

        entity_type = "artist" if ":artist:" in norm_uri else "playlist"
        entity_id = norm_uri.split(":")[-1]
        tracks: List[str] = []

        # 1. Try Spotify embed page which embeds hydration data (__NEXT_DATA__)
        embed_url = f"https://open.spotify.com/embed/{entity_type}/{entity_id}"
        try:
            req = urllib.request.Request(
                embed_url,
                headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:130.0) Gecko/20100101 Firefox/130.0"},
            )
            with urllib.request.urlopen(req, timeout=3.5) as resp:
                html_text = resp.read().decode("utf-8", errors="ignore")
                m = re.search(r"<script id=\"__NEXT_DATA__\"[^>]*>(.*?)</script>", html_text)
                if m:
                    try:
                        data = json.loads(m.group(1))
                        entity = data.get("props", {}).get("pageProps", {}).get("state", {}).get("data", {}).get("entity", {})
                        raw_list = entity.get("trackList", [])
                        for item in raw_list:
                            if item.get("uri"):
                                uri_str = str(item["uri"]).strip()
                                if uri_str.startswith("spotify:track:") and uri_str not in tracks:
                                    tracks.append(uri_str)
                    except Exception:
                        pass

                if not tracks:
                    for track_id in re.findall(r"spotify:track:([a-zA-Z0-9]{22})", html_text):
                        full_uri = f"spotify:track:{track_id}"
                        if full_uri not in tracks:
                            tracks.append(full_uri)
        except Exception as exc:
            logger.debug("Embed tracks resolution failed for %s: %s", norm_uri, exc)

        # 2. Fallback to standard open.spotify.com URL
        if not tracks:
            url = f"https://open.spotify.com/{entity_type}/{entity_id}"
            try:
                req = urllib.request.Request(
                    url,
                    headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:130.0) Gecko/20100101 Firefox/130.0"},
                )
                with urllib.request.urlopen(req, timeout=3.0) as resp:
                    html_text = resp.read().decode("utf-8", errors="ignore")
                    for track_id in re.findall(r"spotify:track:([a-zA-Z0-9]{22})", html_text):
                        full_uri = f"spotify:track:{track_id}"
                        if full_uri not in tracks:
                            tracks.append(full_uri)
            except Exception as exc:
                logger.debug("Standard tracks resolution failed for %s: %s", norm_uri, exc)

        if tracks:
            self._playlist_tracks_cache[norm_uri] = tracks
            self._playlist_first_track_cache[norm_uri] = tracks[0]

        return tracks

    def get_playlist_first_track(self, playlist_uri: str) -> Optional[str]:
        """Fetch the first track URI from a public or personal Spotify playlist or artist."""
        tracks = self.get_playlist_tracks(playlist_uri)
        return tracks[0] if tracks else None

    def play_playlist_uri(self, playlist_uri: str, shuffle: bool = False) -> bool:
        """Start playback of a Spotify playlist.

        Plays the first track directly (avoiding broken ?context=... parameter on Linux D-Bus)
        and tracks playlist songs so next/previous work seamlessly across the whole playlist.
        """
        if not self.ensure_running():
            return False

        self._current_context_type = "playlist"
        self._current_context_name = playlist_uri
        norm_uri = self._normalize_playlist_uri(playlist_uri)
        tracks = self.get_playlist_tracks(norm_uri)
        if tracks and shuffle:
            import random

            shuffled_tracks = list(tracks)
            random.shuffle(shuffled_tracks)
            tracks = shuffled_tracks

        self._active_playlist_tracks = tracks
        self._active_playlist_index = 0

        res = False
        if tracks:
            first_track = tracks[0]
            logger.info("Starting playlist '%s' playback with first track: %s (total tracks: %d)", norm_uri, first_track, len(tracks))
            res = self.open_uri(first_track)
        else:
            logger.info("Starting playlist playback with direct URI: %s", norm_uri)
            res = self.open_uri(norm_uri)
            try:
                player = self._get_player_interface()
                player.LoadContextUri(norm_uri)
            except Exception:
                pass

        self.start_playback_watcher()
        time.sleep(0.4)
        if self.get_playback_status() != "Playing":
            self.play()
        self.minimize_window_async(delay_sec=0.8)
        return res

    def search_and_play_playlist(self, query: str) -> bool:
        """Resolve a playlist query and trigger playback on Spotify."""
        query_clean = query.strip()
        if not query_clean:
            return False

        if not self.ensure_running():
            return False

        if query_clean.lower() in ("random_personal", "my_playlists", "any_personal"):
            res, _ = self.play_random_personal_playlist()
            return res

        playlist_uri = self.resolve_playlist_uri(query_clean)
        if playlist_uri:
            logger.info("Resolved playlist '%s' -> %s", query, playlist_uri)
            return self.play_playlist_uri(playlist_uri)

        # Fallback: Open search in Spotify client
        logger.info("Opening playlist search in Spotify client for: '%s'", query)
        fallback_uri = f"spotify:search:{urllib.parse.quote(query)}"
        self.open_uri(fallback_uri)
        time.sleep(0.4)
        self.play()
        self.minimize_window_async(delay_sec=0.8)
        return True

    # -------------------------------------------------------------------------
    # Artist Continuous Playback & Resolution
    # -------------------------------------------------------------------------

    def _resolve_public_artist_playlist(self, artist_name: str) -> Optional[str]:
        """Resolve an artist's official 'This Is <Artist>' playlist via DuckDuckGo Lite without API keys."""
        url = "https://lite.duckduckgo.com/lite/"
        data = urllib.parse.urlencode({"q": f"spotify playlist This Is {artist_name}"}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                html = r.read().decode("utf-8", errors="ignore")
                matches = re.findall(r"open\.spotify\.com/playlist/([a-zA-Z0-9]{22})", html)
                if matches:
                    # Prefer Spotify editorial playlists (37i9dQZF1 prefix) if available
                    for m in matches:
                        if m.startswith("37i9dQZF1"):
                            return f"spotify:playlist:{m}"
                    return f"spotify:playlist:{matches[0]}"
        except Exception as exc:
            logger.debug("Public artist playlist resolver error for '%s': %s", artist_name, exc)
        return None

    def _resolve_public_artist_uri(self, artist_name: str) -> Optional[str]:
        """Resolve an artist profile URI via DuckDuckGo Lite without API keys."""
        url = "https://lite.duckduckgo.com/lite/"
        data = urllib.parse.urlencode({"q": f"spotify artist {artist_name}"}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                html = r.read().decode("utf-8", errors="ignore")
                matches = re.findall(r"open\.spotify\.com/artist/([a-zA-Z0-9]{22})", html)
                if matches:
                    return f"spotify:artist:{matches[0]}"
        except Exception as exc:
            logger.debug("Public artist URI resolver error for '%s': %s", artist_name, exc)
        return None

    def resolve_artist(self, artist_name: str) -> Optional[str]:
        """Resolve an artist to their official 'This Is' playlist or artist profile URI."""
        name_clean = artist_name.strip()
        if not name_clean:
            return None

        # 1. Official API if credentials exist
        if self.client_id and self.client_secret:
            token = self._access_token or self._fetch_spotify_token()
            if token:
                # First check "This Is <Artist>" playlist
                encoded_q = urllib.parse.quote(f"This Is {name_clean}")
                url = f"https://api.spotify.com/v1/search?q={encoded_q}&type=playlist&limit=1"
                req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
                try:
                    with urllib.request.urlopen(req, timeout=5) as response:
                        result = json.loads(response.read().decode())
                        items = result.get("playlists", {}).get("items", [])
                        if items and items[0].get("uri"):
                            return str(items[0]["uri"])
                except Exception as exc:
                    logger.debug("API search for artist playlist error '%s': %s", name_clean, exc)

                # Fallback to artist profile
                encoded_artist = urllib.parse.quote(name_clean)
                url = f"https://api.spotify.com/v1/search?q={encoded_artist}&type=artist&limit=1"
                req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
                try:
                    with urllib.request.urlopen(req, timeout=5) as response:
                        result = json.loads(response.read().decode())
                        items = result.get("artists", {}).get("items", [])
                        if items and items[0].get("uri"):
                            return str(items[0]["uri"])
                except Exception as exc:
                    logger.debug("API search for artist error '%s': %s", name_clean, exc)

        # 2. Universal zero-credential public resolver: Prefer "This Is <Artist>" playlist
        playlist_uri = self._resolve_public_artist_playlist(name_clean)
        if playlist_uri:
            return playlist_uri

        # 3. Fallback to artist profile URI
        return self._resolve_public_artist_uri(name_clean)

    def play_artist(self, artist_name: str) -> bool:
        """Play songs by a specific artist continuously using context queue."""
        clean_name = artist_name.strip()
        if not clean_name:
            return False

        if not self.ensure_running():
            return False

        resolved_uri = self.resolve_artist(clean_name)
        if resolved_uri:
            logger.info("Resolved artist '%s' -> %s", clean_name, resolved_uri)
            self._current_context_type = "artist"
            self._current_context_name = clean_name
            tracks = self.get_playlist_tracks(resolved_uri)
            if tracks:
                import random

                shuffled_tracks = list(tracks)
                random.shuffle(shuffled_tracks)
                self._active_playlist_tracks = shuffled_tracks
                self._active_playlist_index = 0
                first_track = shuffled_tracks[0]
                logger.info("Starting artist playback with first track: %s (total tracks: %d)", first_track, len(shuffled_tracks))
                res = self.open_uri(first_track)
            else:
                self._active_playlist_tracks = []
                self._active_playlist_index = 0
                logger.info("Starting artist playback with direct URI: %s", resolved_uri)
                res = self.open_uri(resolved_uri)
                try:
                    player = self._get_player_interface()
                    player.LoadContextUri(resolved_uri)
                except Exception:
                    pass

            self.start_playback_watcher()
            time.sleep(0.4)
            if self.get_playback_status() != "Playing":
                self.play()
            self.minimize_window_async(delay_sec=0.8)
            return res

        # Ultimate fallback: search and play in Spotify client
        logger.info("Falling back to search_and_play for artist: '%s'", clean_name)
        return self.search_and_play(f"{clean_name} songs")

    def play_random_personal_playlist(self) -> Tuple[bool, str]:
        """Pick a random playlist from personal my_playlists (or curated pool) and start playback.

        Returns (success: bool, playlist_name: str).
        """
        import random

        if not self.ensure_running():
            return False, ""

        valid_playlists = [
            (name, uri) for name, uri in self.my_playlists.items() if uri and uri.strip()
        ]
        if valid_playlists:
            chosen_name, chosen_uri = random.choice(valid_playlists)
            uri = self._normalize_playlist_uri(chosen_uri)
            display_name = chosen_name.title()
        else:
            display_name, uri = random.choice(self.ENGLISH_RANDOM_POOLS)

        logger.info("Playing random personal playlist: '%s' (%s)", display_name, uri)
        res = self.play_playlist_uri(uri)
        return res, display_name

    def play_next_playlist(self) -> Optional[str]:
        """Rotate to and play the next playlist in personal rotation."""
        if not self.ensure_running():
            return None

        valid_playlists = [
            (name, uri) for name, uri in self.my_playlists.items() if uri and uri.strip()
        ]
        if not valid_playlists:
            default_rotation = [
                ("Bollywood Top 50", "spotify:playlist:4nNVfQ9eWidZXkBKZN5li4"),
                ("Lofi Beats", "spotify:playlist:37i9dQZF1DWWQRwui0ExPn"),
                ("Today's Top Hits", "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M"),
            ]
            self._current_playlist_index = (self._current_playlist_index + 1) % len(default_rotation)
            name, uri = default_rotation[self._current_playlist_index]
            self.play_playlist_uri(uri)
            return name

        self._current_playlist_index = (self._current_playlist_index + 1) % len(valid_playlists)
        name, uri = valid_playlists[self._current_playlist_index]
        self.play_playlist_uri(uri)
        return name.title()

    def play_previous_playlist(self) -> Optional[str]:
        """Rotate to and play the previous playlist in personal rotation."""
        if not self.ensure_running():
            return None

        valid_playlists = [
            (name, uri) for name, uri in self.my_playlists.items() if uri and uri.strip()
        ]
        if not valid_playlists:
            default_rotation = [
                ("Bollywood Top 50", "spotify:playlist:4nNVfQ9eWidZXkBKZN5li4"),
                ("Lofi Beats", "spotify:playlist:37i9dQZF1DWWQRwui0ExPn"),
                ("Today's Top Hits", "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M"),
            ]
            self._current_playlist_index = (self._current_playlist_index - 1) % len(default_rotation)
            name, uri = default_rotation[self._current_playlist_index]
            self.play_playlist_uri(uri)
            return name

        self._current_playlist_index = (self._current_playlist_index - 1) % len(valid_playlists)
        name, uri = valid_playlists[self._current_playlist_index]
        self.play_playlist_uri(uri)
        return name.title()

    # -------------------------------------------------------------------------
    # Multi-Player Video & Browser Controls (YouTube, Firefox, VLC, MPV)
    # -------------------------------------------------------------------------

    def find_active_video_player(self) -> Optional[str]:
        """Discover an active video player or browser media session on D-Bus."""
        try:
            bus = self._get_bus()
            names = bus.list_names()
            video_prefixes = [
                "org.mpris.MediaPlayer2.plasma-browser-integration",
                "org.mpris.MediaPlayer2.vlc",
                "org.mpris.MediaPlayer2.mpv",
                "org.mpris.MediaPlayer2.firefox",
                "org.mpris.MediaPlayer2.chromium",
                "org.mpris.MediaPlayer2.google_chrome",
                "org.mpris.MediaPlayer2.brave",
                "org.mpris.MediaPlayer2.celluloid",
            ]
            for prefix in video_prefixes:
                for name in names:
                    if str(name).startswith(prefix):
                        return str(name)
            for name in names:
                name_str = str(name)
                if name_str.startswith("org.mpris.MediaPlayer2.") and "spotify" not in name_str:
                    return name_str
        except Exception as exc:
            logger.debug("Error listing D-Bus names for video player: %s", exc)
        return None

    def video_next(self) -> bool:
        """Skip to the next video on the active video/browser player."""
        player_bus_name = self.find_active_video_player()
        if not player_bus_name:
            return self.next()
        try:
            import dbus

            bus = self._get_bus()
            player_obj = bus.get_object(player_bus_name, MPRIS_OBJECT_PATH)
            player_iface = dbus.Interface(player_obj, MPRIS_PLAYER_INTERFACE)
            player_iface.Next()
            return True
        except Exception as exc:
            logger.error("Error executing video Next on %s: %s", player_bus_name, exc)
            return False

    def video_previous(self) -> bool:
        """Go back to the previous video on the active video/browser player."""
        player_bus_name = self.find_active_video_player()
        if not player_bus_name:
            return self.previous()
        try:
            import dbus

            bus = self._get_bus()
            player_obj = bus.get_object(player_bus_name, MPRIS_OBJECT_PATH)
            player_iface = dbus.Interface(player_obj, MPRIS_PLAYER_INTERFACE)
            player_iface.Previous()
            return True
        except Exception as exc:
            logger.error("Error executing video Previous on %s: %s", player_bus_name, exc)
            return False

    # -------------------------------------------------------------------------
    # Multilingual Random Music Pools
    # -------------------------------------------------------------------------

    HINDI_RANDOM_POOLS = [
        ("Bollywood Top 50", "spotify:playlist:4nNVfQ9eWidZXkBKZN5li4"),
        ("Hindi Hits", "spotify:playlist:37i9dQZF1DX0XUfTFmNBRM"),
        ("Bollywood Butter", "spotify:playlist:37i9dQZF1DWZNJXX2UeBij"),
        ("Hot Hits Hindi", "spotify:playlist:37i9dQZF1DXdFesNN9TzQT"),
        ("Punjabi 101", "spotify:playlist:37i9dQZF1DX5cZuAhlNjGz"),
        ("Romantic Hindi Hits", "spotify:playlist:37i9dQZF1DWVqfgj8NZEp1"),
    ]

    ENGLISH_RANDOM_POOLS = [
        ("Today's Top Hits", "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M"),
        ("Mega Hit Mix", "spotify:playlist:37i9dQZF1DXbYM3nMM0oPk"),
        ("Global Top 50", "spotify:playlist:37i9dQZF1DX0KBkV284v1O"),
        ("Pop Rising", "spotify:playlist:37i9dQZF1DWUa8ZRTfalHk"),
        ("Chill Hits", "spotify:playlist:37i9dQZF1DX4WYpdgoIcn6"),
        ("All Out 2010s", "spotify:playlist:37i9dQZF1DX5Ejj0EkURtP"),
    ]

    def play_random_music(self, language: str = "auto") -> Tuple[str, str]:
        """Play a random curated playlist from English or Hindi pools.

        Returns (playlist_title, resolved_language).
        """
        import random

        if not self.ensure_running():
            return "", ""

        lang = language.lower().strip()
        if lang == "hindi":
            pool = self.HINDI_RANDOM_POOLS
            resolved_lang = "Hindi"
        elif lang == "english":
            pool = self.ENGLISH_RANDOM_POOLS
            resolved_lang = "English"
        else:
            resolved_lang = random.choice(["Hindi", "English"])
            pool = self.HINDI_RANDOM_POOLS if resolved_lang == "Hindi" else self.ENGLISH_RANDOM_POOLS

        chosen_name, chosen_uri = random.choice(pool)
        logger.info("Playing random %s music: '%s' (%s)", resolved_lang, chosen_name, chosen_uri)
        self.play_playlist_uri(chosen_uri, shuffle=True)
        self._current_context_type = "random_mix"
        self._current_context_name = chosen_name
        return chosen_name, resolved_lang

    def play_something_else(self) -> Tuple[bool, str]:
        """Smart Skip: If currently in an artist or single-track session, rotate to a fresh playlist/mix.
        If already in a playlist or random mix, skip to the next track in the queue.

        Returns (success: bool, status_message: str).
        """
        if not self.ensure_running():
            return False, "Spotify is not running"

        playback_status = self.get_playback_status()
        if playback_status != "Playing":
            name, lang = self.play_random_music(language="auto")
            return True, f"Playing {name}" if name else "Playing music"

        # If user explicitly started an artist or single-track session, or 1-song playlist, switch away
        if self._current_context_type in ("artist", "track") or len(self._active_playlist_tracks) == 1:
            logger.info(
                "Smart Skip: Rotating out of %s session '%s' (tracks=%d) to a fresh mix.",
                self._current_context_type,
                self._current_context_name,
                len(self._active_playlist_tracks),
            )
            if self.my_playlists:
                success, name = self.play_random_personal_playlist()
                if success:
                    return True, f"Playing your {name} playlist"
            name, lang = self.play_random_music(language="auto")
            return True, f"Playing {name}" if name else "Playing music"

        # Otherwise, in a general playlist or mix, skip to next track in queue
        logger.info("Smart Skip: In %s session, advancing to next track.", self._current_context_type or "playlist")
        self._advance_mpris_next()
        return True, "Next track"
