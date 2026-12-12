"""Song recognition module for Mini Alexa.

Captures audio from desktop output monitor (@DEFAULT_MONITOR@) and/or
microphone (@DEFAULT_SOURCE@) and recognizes songs via Shazam (shazamio).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
from dataclasses import dataclass
import logging
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Callable, Optional, Tuple

try:
    from shazamio import Shazam
    _HAS_SHAZAMIO = True
except ImportError:
    _HAS_SHAZAMIO = False

logger = logging.getLogger("mini_alexa.song_recognizer")


@dataclass
class RecognizedSong:
    """Represents a recognized musical track."""

    title: str
    artist: str
    genre: Optional[str] = None
    shazam_key: Optional[str] = None
    raw: Optional[dict] = None

    @property
    def query(self) -> str:
        """Formatted search query suitable for Spotify."""
        if self.artist:
            return f"{self.title} {self.artist}".strip()
        return self.title.strip()


class SongRecognizer:
    """Manages dual-source audio capture and Shazam fingerprint matching."""

    def __init__(
        self,
        sample_duration: float = 7.0,
        whisper_transcriber: Optional[Callable[[str], Optional[str]]] = None,
    ) -> None:
        self.sample_duration = sample_duration
        self.whisper_transcriber = whisper_transcriber

    def record_audio_samples(
        self,
        duration_sec: Optional[float] = None,
        target_dir: Optional[Path] = None,
    ) -> Tuple[Optional[Path], Optional[Path]]:
        """Record concurrent audio from desktop monitor and mic using ffmpeg.

        Args:
            duration_sec: Length of audio to capture (defaults to sample_duration).
            target_dir: Optional output directory; defaults to a temporary folder.

        Returns:
            Tuple of (desktop_wav_path, mic_wav_path). Elements are None on failure.
        """
        dur = max(2.0, float(duration_sec or self.sample_duration))
        base_dir = Path(target_dir) if target_dir else Path(tempfile.mkdtemp(prefix="alexa_song_rec_"))
        base_dir.mkdir(parents=True, exist_ok=True)

        desktop_path = base_dir / "desktop.wav"
        mic_path = base_dir / "mic.wav"

        # Attempt concurrent capture of both desktop monitor and microphone via pulse
        cmd_dual = [
            "ffmpeg", "-y",
            "-f", "pulse", "-i", "@DEFAULT_MONITOR@",
            "-f", "pulse", "-i", "@DEFAULT_SOURCE@",
            "-map", "0:a", "-t", str(dur), str(desktop_path),
            "-map", "1:a", "-t", str(dur), str(mic_path),
        ]

        try:
            res = subprocess.run(
                cmd_dual,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=dur + 5.0,
            )
            if res.returncode == 0:
                d_ok = desktop_path.exists() and desktop_path.stat().st_size > 1000
                m_ok = mic_path.exists() and mic_path.stat().st_size > 1000
                return (desktop_path if d_ok else None, mic_path if m_ok else None)
        except Exception as exc:
            logger.debug("Dual audio recording failed: %s. Falling back to single-source capture.", exc)

        # Fallback 1: Record desktop monitor only
        try:
            cmd_desktop = [
                "ffmpeg", "-y",
                "-f", "pulse", "-i", "@DEFAULT_MONITOR@",
                "-t", str(dur), str(desktop_path),
            ]
            subprocess.run(
                cmd_desktop,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=dur + 4.0,
            )
        except Exception:
            pass

        # Fallback 2: Record microphone only
        try:
            cmd_mic = [
                "ffmpeg", "-y",
                "-f", "pulse", "-i", "default",
                "-t", str(dur), str(mic_path),
            ]
            subprocess.run(
                cmd_mic,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=dur + 4.0,
            )
        except Exception:
            pass

        d_ok = desktop_path.exists() and desktop_path.stat().st_size > 1000
        m_ok = mic_path.exists() and mic_path.stat().st_size > 1000
        return (desktop_path if d_ok else None, mic_path if m_ok else None)

    async def _async_recognize(self, audio_path: Path) -> Optional[RecognizedSong]:
        """Query Shazam with an audio file and parse the track metadata."""
        if not _HAS_SHAZAMIO:
            logger.error("shazamio package is not installed.")
            return None

        shazam = Shazam()
        try:
            data = await shazam.recognize(str(audio_path))
            track = data.get("track")
            if track and isinstance(track, dict):
                title = track.get("title", "").strip()
                artist = track.get("subtitle", "").strip()
                if title:
                    genre = None
                    genres = track.get("genres")
                    if isinstance(genres, dict):
                        genre = genres.get("primary")
                    key = track.get("key")
                    return RecognizedSong(
                        title=title,
                        artist=artist,
                        genre=genre,
                        shazam_key=str(key) if key else None,
                        raw=track,
                    )
        except Exception as exc:
            logger.warning("Shazam recognition request failed for %s: %s", audio_path, exc)
        finally:
            try:
                await shazam.close()
            except Exception:
                pass
        return None

    def _execute_coro(self, coro) -> Optional[RecognizedSong]:
        """Safely execute an async coroutine across sync and async contexts."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop and loop.is_running():
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                return executor.submit(asyncio.run, coro).result()
        else:
            return asyncio.run(coro)

    def recognize(self, duration_sec: Optional[float] = None) -> Optional[RecognizedSong]:
        """Record audio and recognize the song playing on desktop or mic.

        Tries desktop output monitor first (clean lossless digital capture),
        then falls back to microphone capture.

        Args:
            duration_sec: Sampling window duration in seconds.

        Returns:
            RecognizedSong if successfully identified, or None.
        """
        temp_dir = Path(tempfile.mkdtemp(prefix="alexa_song_eval_"))
        try:
            desktop_wav, mic_wav = self.record_audio_samples(
                duration_sec=duration_sec,
                target_dir=temp_dir,
            )

            # 1. Try desktop audio first if captured
            if desktop_wav and desktop_wav.exists() and desktop_wav.stat().st_size > 1000:
                logger.debug("Attempting Shazam recognition on desktop audio sample...")
                match = self._execute_coro(self._async_recognize(desktop_wav))
                if match:
                    logger.info("Recognized song from desktop audio: %s by %s", match.title, match.artist)
                    return match

            # 2. Try microphone audio (e.g. phone speaker, room playback)
            if mic_wav and mic_wav.exists() and mic_wav.stat().st_size > 1000:
                logger.debug("Attempting Shazam recognition on microphone sample...")
                match = self._execute_coro(self._async_recognize(mic_wav))
                if match:
                    logger.info("Recognized song from microphone: %s by %s", match.title, match.artist)
                    return match

                # 3. Stage 2 Fallback: If user was singing/humming lyrics without studio music backing
                if self.whisper_transcriber:
                    logger.debug("Attempting Whisper lyrics transcription for singing...")
                    lyrics = self.whisper_transcriber(str(mic_wav))
                    if lyrics and len(lyrics.split()) >= 2:
                        logger.info("Recognized sung lyrics: '%s'", lyrics)
                        return RecognizedSong(
                            title=lyrics,
                            artist="",
                            raw={"source": "singing", "lyrics": lyrics},
                        )

            logger.info("No song match found on desktop or microphone audio.")
            return None
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
