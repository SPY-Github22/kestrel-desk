"""Windows Media & Spotify Controller via SMTC (winsdk), VK_MEDIA keys, and spotify: URIs."""

from __future__ import annotations

import asyncio
import logging
import os
import urllib.parse
from typing import Optional, Tuple

from src.media.spotify_controller import TrackInfo

logger = logging.getLogger(__name__)


class WindowsMediaController:
    """Provides Spotify/media playback control on Windows without MPRIS D-Bus."""

    def __init__(self, system_controller=None) -> None:
        self._system = system_controller

    def start_playback_watcher(self) -> None:
        return

    def stop_playback_watcher(self) -> None:
        return

    def is_running(self) -> bool:
        if os.name != "nt":
            return False
        try:
            import psutil

            return any("spotify" in (p.info.get("name") or "").lower() for p in psutil.process_iter(["name"]))
        except Exception:
            return False

    def _smtc_session(self):
        if os.name != "nt":
            return None
        try:
            from winsdk.windows.media.control import GlobalSystemMediaTransportControlsSessionManager

            async def _get():
                mgr = await GlobalSystemMediaTransportControlsSessionManager.request_async()
                sessions = list(mgr.get_sessions())
                for s in sessions:
                    if "spotify" in (s.source_app_user_model_id or "").lower():
                        return s
                return mgr.get_current_session()

            return asyncio.run(_get())
        except Exception:
            return None

    def get_playback_status(self) -> str:
        session = self._smtc_session()
        if session is None:
            return "Stopped"
        try:
            info = session.get_playback_info()
            # PlaybackStatus: 4 == Playing, 5 == Paused
            if int(info.playback_status) == 4:
                return "Playing"
            if int(info.playback_status) == 5:
                return "Paused"
        except Exception:
            pass
        return "Stopped"

    def get_current_track(self) -> Optional[TrackInfo]:
        session = self._smtc_session()
        if session is None:
            return None
        try:
            props = asyncio.run(session.try_get_media_properties_async())
            title = (props.title or "").strip()
            artist = (props.artist or "").strip()
            album = (props.album_title or "").strip()
            if not title:
                return None
            return TrackInfo(title=title, artist=artist, album=album, uri="", track_id="")
        except Exception:
            return None

    def get_volume(self) -> Tuple[float, bool]:
        return (0.75, False)

    def set_volume(self, level: float) -> bool:
        if self._system is not None:
            ok, _ = self._system.adjust_volume("set", int(round(max(0.0, min(1.0, level)) * 100)))
            return ok
        return False

    @staticmethod
    def _send_media_key(vk: int) -> bool:
        if os.name != "nt":
            return False
        try:
            import ctypes

            ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
            ctypes.windll.user32.keybd_event(vk, 0, 2, 0)
            return True
        except Exception:
            return False

    def play(self) -> bool:
        session = self._smtc_session()
        if session is not None:
            try:
                return bool(asyncio.run(session.try_play_async()))
            except Exception:
                pass
        return self._send_media_key(0xB3)  # VK_MEDIA_PLAY_PAUSE

    def pause(self) -> bool:
        session = self._smtc_session()
        if session is not None:
            try:
                return bool(asyncio.run(session.try_pause_async()))
            except Exception:
                pass
        return self._send_media_key(0xB3)

    def play_pause(self) -> bool:
        return self._send_media_key(0xB3)

    def next_track(self) -> bool:
        session = self._smtc_session()
        if session is not None:
            try:
                return bool(asyncio.run(session.try_skip_next_async()))
            except Exception:
                pass
        return self._send_media_key(0xB0)  # VK_MEDIA_NEXT_TRACK

    def previous_track(self) -> bool:
        session = self._smtc_session()
        if session is not None:
            try:
                return bool(asyncio.run(session.try_skip_previous_async()))
            except Exception:
                pass
        return self._send_media_key(0xB1)  # VK_MEDIA_PREV_TRACK

    def ensure_running(self) -> bool:
        if self.is_running():
            return True
        if os.name == "nt":
            try:
                os.startfile("spotify:")  # type: ignore[attr-defined]
                return True
            except Exception:
                pass
        return False

    def search_and_play(self, query: str) -> Tuple[bool, str, Optional[TrackInfo]]:
        clean = (query or "").strip()
        if not clean:
            return False, "Specify a song or artist to play.", None
        if os.name == "nt":
            try:
                os.startfile(f"spotify:search:{urllib.parse.quote(clean)}")  # type: ignore[attr-defined]
                return True, f"Searching Spotify for {clean}.", None
            except Exception as exc:
                return False, f"Could not open Spotify: {exc}", None
        return False, "Spotify URI launch requires Windows.", None
