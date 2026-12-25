"""Mini Alexa Lockscreen Daemon.

Integrates VoiceEngine, IntentParser, SpotifyController, TTSFeedback,
and the circular lockscreen overlay widget into a unified background daemon.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import logging
from pathlib import Path
import re
import signal
import subprocess
import sys
from dataclasses import dataclass
from functools import partial
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

# Ensure project root is in sys.path
_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from PyQt6.QtWidgets import QApplication

from src.ui.circle_widget import AlexaLockscreenWidget, CircleState
from src.core.command_router import CommandRouter
from src.core.conversation_context import ConversationContext
from src.core.browser_commands import BrowserTabCommand
from src.desktop.browser_controller import BrowserResult, BrowserTabController
from src.desktop.desktop_controller import DesktopController, format_clipboard_readout
from src.desktop.linux_platform_adapter import LinuxPlatformAdapter
from src.desktop.meet_controller import MeetController, MeetSequence
from src.desktop.notes_session import LiveNotesSession, NotesClipboard
from src.core.intent_parser import (
    IntentParser,
    IntentType,
    ParsedIntent,
    extract_device_target,
    get_capabilities_summary,
    get_sassy_how_are_you_response,
    parse_confirmation_reply,
)
from src.core.ipc_server import AlexaIPCServer
from src.core.memory_store import MemoryStore
from src.core.note_formatter import note_command
from src.core.phrase_matcher import parse_duration_seconds
from src.core.readback import choice_index, format_choices, format_readback, looks_like_choice
from src.core.web_targets import assess_url_safety, chrome_url, context_web_url, extract_first_url, peek_url_redirects
from src.platform_factory import (
    create_desktop_controller,
    create_media_controller,
    create_screen_locator,
    create_system_controller,
    get_windows_vision_hooks,
)
from src.vision.screen_locator import ScreenLocator, WindowInfo, is_risky_target, window_at_point
from src.vision.screen_reader import ScreenContextMonitor, ScreenReader, ScreenSnapshot
from src.ui.screen_pointer_overlay import ScreenPointerOverlay
from src.voice.song_recognizer import SongRecognizer
from src.voice.speaker_verifier import SpeakerVerificationError
from src.media.spotify_controller import SpotifyController
from src.desktop.system_controller import SystemController
from src.desktop.system_telemetry import SystemTelemetryMonitor, format_system_status_summary
from src.desktop.timer_manager import TimerEntry, TimerManager, format_duration_speech
from src.desktop.reminder_manager import ReminderManager
from src.ui.tray_icon import LockscreenMonitor, MiniAlexaTrayIcon
from src.voice.voice_engine import TTSFeedback, VoiceEngine
from src.desktop.web_search import WebSearchClient

logger = logging.getLogger("mini_alexa")


@dataclass
class PendingConfirmation:
    """Deferred risky action awaiting explicit user voice/CLI confirmation."""

    description: str
    callback: Callable[[], Tuple[bool, str]]
    expires_at: float
    local_only: bool = False
    affirmative: Optional[str] = None


@dataclass
class ClarificationChoice:
    label: str
    aliases: Tuple[str, ...]
    callback: Callable[[], Tuple[bool, str]]


@dataclass
class PendingClarification:
    """Rare missing-slot question asked by Alexa (12s TTL)."""

    kind: str
    prompt: str
    template: str
    expires_at: float
    screen_snapshot: Optional[ScreenSnapshot] = None
    choices: Tuple[ClarificationChoice, ...] = ()


class MiniAlexaDaemon:
    """Core daemon managing voice capture, intent parsing, playback, and overlay UI."""

    def __init__(
        self,
        spotify_controller: Optional[SpotifyController] = None,
        intent_parser: Optional[IntentParser] = None,
        tts: Optional[TTSFeedback] = None,
        widget: Optional[AlexaLockscreenWidget] = None,
        tray_icon: Optional[MiniAlexaTrayIcon] = None,
        lockscreen_monitor: Optional[LockscreenMonitor] = None,
        song_recognizer: Optional[SongRecognizer] = None,
        desktop_controller: Optional[DesktopController] = None,
        screen_locator: Optional[ScreenLocator] = None,
        pointer_overlay: Optional[ScreenPointerOverlay] = None,
        system_controller: Optional[SystemController] = None,
        timer_manager: Optional[TimerManager] = None,
        conversation_context: Optional[ConversationContext] = None,
        memory_store: Optional[MemoryStore] = None,
        telemetry_monitor: Optional[SystemTelemetryMonitor] = None,
        web_search: Optional[WebSearchClient] = None,
        model_path: Optional[str] = None,
        enable_tts: bool = True,
    ) -> None:
        self.desktop = desktop_controller or create_desktop_controller()
        self.screen_locator = screen_locator or create_screen_locator()
        self.context = conversation_context or ConversationContext()
        self.lockscreen_monitor = lockscreen_monitor
        atspi = getattr(self.screen_locator, "_atspi_finder", None)
        collect_nodes = getattr(atspi, "_collect_live_nodes", None)
        provider = getattr(self.screen_locator, "_provider", None)
        win_hooks = get_windows_vision_hooks()
        self.screen_reader = ScreenReader(
            window_lister=self.screen_locator._window_lister,
            atspi_collector=partial(collect_nodes, include_link_urls=True) if collect_nodes else None,
            cursor_provider=win_hooks["cursor_provider"] or getattr(provider, "get_cursor_pos", None),
            capture_fn=win_hooks["capture_fn"],
            qr_fn=win_hooks["qr_fn"],
            context_sampler=getattr(provider, "get_screen_context", None),
            desktop_size_provider=getattr(provider, "get_desktop_size", None),
            remember_link=self.context.remember_screen_link,
        )
        self.screen_context_monitor = ScreenContextMonitor(self.screen_reader, is_locked=self._is_screen_locked)
        self.browser_tabs = BrowserTabController(self.screen_locator, self.desktop)
        self._chain_context = threading.local()
        self.pointer_overlay = pointer_overlay
        self.system = system_controller or create_system_controller(self.screen_locator)
        self.spotify = spotify_controller or create_media_controller(self.system)
        self.timers = timer_manager or TimerManager(on_timer_expired=self._on_timer_expired)
        self.memory = memory_store or MemoryStore()
        self.reminders = ReminderManager(self.memory, self._on_reminder_due)
        disk_high_pct = 98
        use_neural_tts = False
        tts_voice = "en-us+f3"
        wake_word = "hey kestrel"
        cfg_data = {}
        cfg_path = Path(_PROJECT_ROOT) / "config.json"
        if cfg_path.is_file():
            try:
                loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
                cfg_data = loaded if isinstance(loaded, dict) else {}
                disk_high_pct = int(cfg_data.get("telemetry_disk_high_pct", 98))
                use_neural_tts = bool(cfg_data.get("use_neural_tts", False))
                default_voice = "en-US-AriaNeural" if use_neural_tts else "en-us+f3"
                tts_voice = str(cfg_data.get("tts_voice", default_voice))
                wake_word = str(cfg_data.get("wake_word", "hey kestrel")).strip().lower() or "hey kestrel"
            except Exception:
                pass
        self.wake_word = wake_word
        self.telemetry = telemetry_monitor or SystemTelemetryMonitor(
            on_alert=self._on_telemetry_alert,
            disk_high_pct=disk_high_pct,
        )
        self.web_search = web_search or WebSearchClient()
        self.parser = intent_parser or IntentParser(
            extra_app_names=self.system.list_known_app_names(),
            wake_word=wake_word,
        )
        self.command_router = CommandRouter(
            LinuxPlatformAdapter(self._dispatch_linux_intent), self.memory, self.parser, self.context, self.web_search,
        )
        self.tts = tts or TTSFeedback(voice=tts_voice, use_neural=use_neural_tts)
        if isinstance(self.tts, TTSFeedback):
            self.tts.set_on_speech_finished(self._on_speech_finished)
        self.widget = widget
        self.tray = tray_icon
        self.enable_tts = enable_tts
        self._was_playing_before_wake = False
        self._interaction_lock = threading.Lock()
        self._idle_timer: Optional[threading.Timer] = None
        self.is_dictating: bool = False
        self._last_dictation_time: float = 0.0
        self._notes_session: Optional[LiveNotesSession] = None
        self._notes_lock = threading.Lock()
        self._notes_finishing = False
        self._notes_clipboard = NotesClipboard()
        self.meet = MeetController(
            self.screen_locator, self.desktop, is_locked=self._is_screen_locked,
            paste_text=lambda text, focused: self._notes_clipboard.paste(text, focused, self.desktop.paste),
        )
        self._confirmation_lock = threading.Lock()
        self._speaker_setting_lock = threading.Lock()
        self._pending_confirmation: Optional[PendingConfirmation] = None
        self._pending_clarification: Optional[PendingClarification] = None
        self._recent_window_ids: Dict[str, List[str]] = {}
        self.link = None
        if cfg_data.get("link_enabled") is True:
            try:
                from src.desktop.link_controller import DesktopLinkController

                directory = Path(self.memory.db_path).expanduser().parent / "link"
                self.link = DesktopLinkController(self, directory, cfg_data)
            except (ImportError, OSError, ValueError):
                logger.exception("Could not configure Kestrel Link.")

        # Initialize real-time IPC server for Quickshell lockscreen widget
        self.ipc = AlexaIPCServer(
            on_wake_requested=self.trigger_manual_wake,
            on_command_requested=self.execute_terminal_command,
            on_toggle_enabled=self.set_wake_word_enabled,
            initial_enabled=True,
        )

        if self.lockscreen_monitor:
            self.lockscreen_monitor.lock_state_changed.connect(self._on_lock_state_changed)
            self._on_lock_state_changed(self.lockscreen_monitor.is_locked)

        if self.tray:
            self.tray._on_toggle_wake_word = self.set_wake_word_enabled
            if self.link is not None:
                self.tray.add_link_actions(
                    self.link.show_pairing, self.link.set_paused, lambda: self.link is not None and self.link.service.paused,
                )

        # Initialize VoiceEngine with event callbacks
        kwargs = {}
        if model_path:
            kwargs["model_path"] = model_path
        wake_phrases = [self.wake_word] if " " in self.wake_word else [self.wake_word, f"hey {self.wake_word}"]

        self.voice_engine = VoiceEngine(
            tts_feedback=self.tts,
            wake_phrases=wake_phrases,
            on_wake_detected=self.on_wake_detected,
            on_authorized_command=self.on_command_captured,
            on_listening_timeout=self.on_listening_timeout,
            on_notes_chunk_captured=self.on_notes_chunk_captured,
            **kwargs,
        )
        if self.link is not None:
            self.voice_engine.on_wake_claim = self.link.service.should_answer_wake
        if self.memory.get_fact("speaker lock") == "on":
            self.voice_engine.set_speaker_lock(True)

        if song_recognizer:
            self.recognizer = song_recognizer
        else:
            def _transcribe_singing(audio_path: str) -> Optional[str]:
                try:
                    if hasattr(self.voice_engine, "model") and self.voice_engine.model:
                        segments, _ = self.voice_engine.model.transcribe(
                            audio_path,
                            beam_size=5,
                            vad_filter=True,
                        )
                        text = " ".join(s.text.strip() for s in segments).strip()
                        hallucinations = {"thank you", "thanks for watching", "subtitles by", "subscribe", "[music]"}
                        if text.lower() in hallucinations or len(text.split()) < 2:
                            return None
                        return text
                except Exception as exc:
                    logger.debug("Singing transcription error: %s", exc)
                return None

            self.recognizer = SongRecognizer(sample_duration=7.0, whisper_transcriber=_transcribe_singing)

    def set_wake_word_enabled(self, enabled: bool) -> None:
        """Enable or pause wake word spotting."""
        logger.info("Setting daemon wake word enabled: %s", enabled)
        self.voice_engine.set_wake_word_enabled(enabled)
        if self.tray and self.tray._wake_word_enabled != enabled:
            self.tray.set_wake_word_enabled(enabled)
        if hasattr(self, "ipc") and self.ipc and self.ipc.enabled != enabled:
            self.ipc.enabled = enabled
            self.ipc.broadcast(self.ipc.current_state, self.ipc.current_text, enabled=enabled)

    def trigger_manual_wake(self) -> None:
        """Trigger wake word manually (e.g. from lockscreen UI click)."""
        logger.info("Manual wake triggered via IPC.")
        self.voice_engine._trigger_wake()

    def _on_lock_state_changed(self, is_locked: bool) -> None:
        """Show overlay on lockscreen; keep screen clean while on the desktop."""
        if self.widget:
            self.widget.set_locked(is_locked)
        if is_locked:
            # If media/Spotify is actively playing when screen locks, mute Quickshell audio
            try:
                if self.spotify.is_running() and self.spotify.get_playback_status() == "Playing":
                    self._mute_quickshell_audio(True)
            except Exception:
                pass

    def _mute_quickshell_audio(self, mute: bool) -> None:
        """Actively mute or unmute Quickshell lockscreen audio stream via pactl."""
        try:
            raw = subprocess.check_output(["pactl", "list", "sink-inputs"], text=True, stderr=subprocess.DEVNULL)
            blocks = raw.split("Sink Input #")
            for block in blocks[1:]:
                lines = block.splitlines()
                if not lines:
                    continue
                input_id = lines[0].strip()
                block_lower = block.lower()
                if "quickshell" in block_lower:
                    val = "1" if mute else "0"
                    subprocess.run(
                        ["pactl", "set-sink-input-mute", input_id, val],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    logger.debug("Quickshell sink input #%s mute set to %s", input_id, val)
        except Exception as exc:
            logger.debug("Failed to set quickshell sink input mute: %s", exc)

    def on_wake_detected(self) -> None:
        """Triggered immediately when wake word ('Alexa') is recognized."""
        logger.info("Wake word detected! Activating listening state...")
        self._update_interaction(CircleState.LISTENING, "Listening...")
        # Mute lockscreen ambient sounds immediately while listening
        self._mute_quickshell_audio(True)
        # Smart music ducking: pause music while listening so user voice is clear
        try:
            if self.spotify.is_running() and self.spotify.get_playback_status() == "Playing":
                self._was_playing_before_wake = True
                self.spotify.pause()
            else:
                self._was_playing_before_wake = False
        except Exception as exc:
            logger.debug("Playback status check error on wake: %s", exc)
            self._was_playing_before_wake = False

    def on_listening_timeout(self) -> None:
        """Triggered if user stopped speaking or remained silent."""
        logger.info("Listening window timed out without valid speech.")

        if self.is_dictating:
            now = time.monotonic()
            if self._last_dictation_time and (now - self._last_dictation_time) > 20.0:
                logger.info("Dictation timed out after 20s of silence.")
                self.is_dictating = False
                self._notify("Dictation stopped due to silence.", CircleState.IDLE)
                return
            # Keep recording window active during continuous dictation
            logger.debug("Dictation active: re-arming recording window.")
            self.voice_engine._trigger_wake()
            return

        self._update_interaction(CircleState.IDLE)
        # Resume playback if we paused for wake word
        if self._was_playing_before_wake:
            self._was_playing_before_wake = False
            self.spotify.play()
        else:
            # Unmute lockscreen sounds if no music was playing
            self._mute_quickshell_audio(False)

    def on_command_captured(self, raw_transcript: str, generation: Optional[int] = None) -> None:
        """Triggered when user finishes speaking a command utterance."""
        if not self.voice_engine.voice_dispatch_allowed(generation):
            return
        logger.info("Raw transcript captured: '%s'", raw_transcript)
        self._update_interaction(CircleState.PROCESSING, "Thinking...")

        # Dispatch command processing in a worker thread so UI never blocks
        threading.Thread(
            target=self._process_captured_command,
            args=(raw_transcript, generation),
            daemon=True,
        ).start()

    def _process_captured_command(self, raw_transcript: str, generation: Optional[int] = None) -> None:
        if not self.voice_engine.voice_dispatch_allowed(generation):
            return
        try:
            self.process_command(raw_transcript)
        except Exception:
            logger.exception("Voice command processing failed")
            self._notify("I couldn't finish that command.", CircleState.IDLE)

    def process_command(self, raw_transcript: str, _routine_depth: int = 0) -> bool:
        """Parse spoken command and dispatch actions; returns False if step failed."""
        if self.is_dictating and note_command(raw_transcript) == "start":
            self.is_dictating = False
        # Dictation mode: continuously stream recognized speech to active window
        if self.is_dictating:
            parsed: ParsedIntent = self.parser.parse(raw_transcript)
            if parsed.intent in (IntentType.STOP_LISTENING, IntentType.SPEAKER_LOCK_ON, IntentType.SPEAKER_LOCK_OFF):
                handled = self._dispatch_desktop_and_system_intent(parsed, raw_transcript, True, True)
                return bool(handled and handled[0])
            if parsed.intent == IntentType.STOP_DICTATION:
                self.is_dictating = False
                self._notify("Dictation stopped.", CircleState.RESPONDING)
                return

            text_to_type = parsed.query if parsed.intent == IntentType.TYPE_TEXT else raw_transcript
            if text_to_type:
                logger.info("Dictating text to active window: '%s'", text_to_type)
                self.desktop.type_text(text_to_type)
                self._last_dictation_time = time.monotonic()
                self._notify(f"Typed: {text_to_type}", CircleState.RESPONDING, speak=False)

            time.sleep(0.1)
            self.voice_engine._trigger_wake()
            return

        # Check active confirmation or clarification gate first
        conf_res = self._try_consume_confirmation(raw_transcript, speak=True)
        if conf_res is not None:
            return conf_res[0]
        clar_res = self._try_consume_clarification(raw_transcript, speak=True, arm_voice=True)
        if clar_res is not None:
            return clar_res[0]

        if self.link is not None and (linked := self.link.handle(raw_transcript)) is not None:
            self._notify(linked["message"], CircleState.RESPONDING, local_only=True)
            if linked.get("confirmation_required"):
                pending = self.link.confirmation()

                def rearm_link() -> None:
                    time.sleep(1.3)
                    while self.link is not None and self.link.confirmation() is pending and self.tts.is_speaking() is True:
                        time.sleep(0.1)
                    if pending is not None and self.link is not None and self.link.confirmation() is pending:
                        self.voice_engine._trigger_wake()

                threading.Thread(target=rearm_link, daemon=True).start()
            return bool(linked.get("ok"))
        if self.link is None and extract_device_target(raw_transcript)[0] is not None:
            self._notify("Kestrel Link is disabled.", CircleState.IDLE, local_only=True)
            return False

        # Support "click there" / "click it" directly using last pointed coordinate
        ctx_click = self.context.resolve_click_target(raw_transcript)
        if ctx_click is not None:
            ok_click, _ = self._execute_context_click(ctx_click, speak=True, arm_voice_confirm=True)
            return ok_click
        if self.context.is_anaphoric_click(raw_transcript):
            msg = "I don't have an active screen target highlighted right now. Ask me to find it first."
            self._notify(msg, CircleState.IDLE, speak=True)
            return False

        if _routine_depth < 2:
            routine = self.memory.get_routine(raw_transcript)
            if routine is not None:
                logger.info("Expanding saved routine '%s' -> '%s'", routine.trigger, routine.command_chain)
                return self.process_command(routine.command_chain, _routine_depth=_routine_depth + 1)

        resolved_full = self._resolve_command_text(raw_transcript)
        clar_early = self._maybe_ask_clarification(resolved_full, speak=True, arm_voice=True)
        if clar_early is not None:
            return True
        clauses = self._command_clauses(raw_transcript, resolved_full)
        if len(clauses) > 1:
            self._run_chained_voice_commands(clauses, _routine_depth=_routine_depth)
            return True

        parsed: ParsedIntent = self.parser.parse(resolved_full)
        logger.info("Parsed intent: %s (query=%s, value=%s)", parsed.intent.name, parsed.query, parsed.value)

        # 1. Search and Play Song/Artist
        if parsed.intent == IntentType.SEARCH_AND_PLAY and parsed.query:
            self._was_playing_before_wake = False
            response_text = f"Playing {parsed.query}"
            self._notify(response_text, CircleState.RESPONDING)
            self.spotify.search_and_play(parsed.query)

        # 1b. Play Songs of Specific Artist
        elif parsed.intent == IntentType.PLAY_ARTIST and parsed.query:
            self._was_playing_before_wake = False
            response_text = f"Playing songs by {parsed.query.title()}"
            self._notify(response_text, CircleState.RESPONDING)
            self.spotify.play_artist(parsed.query)

        # 2. Play Playlist (Personal or Public)
        elif parsed.intent == IntentType.PLAY_PLAYLIST and parsed.query:
            self._was_playing_before_wake = False
            if parsed.query.lower() in ("random_personal", "my_playlists", "any_personal"):
                success, name = self.spotify.play_random_personal_playlist()
                text = f"Playing your {name} playlist" if name else "Playing from your playlists"
                self._notify(text, CircleState.RESPONDING)
            else:
                response_text = f"Playing playlist {parsed.query}"
                self._notify(response_text, CircleState.RESPONDING)
                self.spotify.search_and_play_playlist(parsed.query)

        # 3. Play Random Music (Hindi / English / Auto)
        elif parsed.intent == IntentType.PLAY_RANDOM_MUSIC:
            self._was_playing_before_wake = False
            lang = parsed.query or "auto"
            name, resolved_lang = self.spotify.play_random_music(language=lang)
            text = f"Playing {name}" if name else f"Playing {resolved_lang} music"
            self._notify(text, CircleState.RESPONDING)

        # 4. Plain Play / Resume
        elif parsed.intent == IntentType.PLAY:
            self._was_playing_before_wake = False
            self._notify("Resuming Spotify", CircleState.RESPONDING)
            self.spotify.play()

        # 3. Pause / Stop
        elif parsed.intent == IntentType.PAUSE:
            self._was_playing_before_wake = False
            self._notify("Paused", CircleState.RESPONDING)
            self.spotify.pause()

        # 4. Next / Skip
        elif parsed.intent == IntentType.NEXT:
            self._notify("Next track", CircleState.RESPONDING)
            self.spotify.next()

        # 4b. Play Something Else / Smart Skip
        elif parsed.intent == IntentType.PLAY_SOMETHING_ELSE:
            self._was_playing_before_wake = False
            success, msg = self.spotify.play_something_else()
            self._notify(msg, CircleState.RESPONDING)

        # 5. Previous / Back
        elif parsed.intent == IntentType.PREVIOUS:
            self._notify("Previous track", CircleState.RESPONDING)
            self.spotify.previous()

        # 6. Next Video
        elif parsed.intent == IntentType.NEXT_VIDEO:
            self._notify("Next video", CircleState.RESPONDING)
            self.spotify.video_next()

        # 7. Previous Video
        elif parsed.intent == IntentType.PREVIOUS_VIDEO:
            self._notify("Previous video", CircleState.RESPONDING)
            self.spotify.video_previous()

        # 8. Next Playlist
        elif parsed.intent == IntentType.NEXT_PLAYLIST:
            name = self.spotify.play_next_playlist()
            msg = f"Playing {name}" if name else "Next playlist"
            self._notify(msg, CircleState.RESPONDING)

        # 9. Previous Playlist
        elif parsed.intent == IntentType.PREVIOUS_PLAYLIST:
            name = self.spotify.play_previous_playlist()
            msg = f"Playing {name}" if name else "Previous playlist"
            self._notify(msg, CircleState.RESPONDING)

        # 6. Volume Up
        elif parsed.intent == IntentType.VOLUME_UP:
            step = parsed.value or 10
            self.spotify.volume_up(step)
            vol, _ = self.spotify.get_volume()
            self._notify(f"Volume {int(vol * 100)} percent", CircleState.RESPONDING)

        # 7. Volume Down
        elif parsed.intent == IntentType.VOLUME_DOWN:
            step = parsed.value or 10
            self.spotify.volume_down(step)
            vol, _ = self.spotify.get_volume()
            self._notify(f"Volume {int(vol * 100)} percent", CircleState.RESPONDING)

        # 8. Set Specific Volume Level
        elif parsed.intent == IntentType.SET_VOLUME and parsed.value is not None:
            self.spotify.set_volume(parsed.value)
            self._notify(f"Volume {parsed.value} percent", CircleState.RESPONDING)

        # 9. Mute
        elif parsed.intent == IntentType.MUTE:
            self.spotify.set_mute(True)
            self._notify("Muted", CircleState.RESPONDING)

        # 10. Unmute
        elif parsed.intent == IntentType.UNMUTE:
            self.spotify.set_mute(False)
            self._notify("Unmuted", CircleState.RESPONDING)

        # 11. Toggle Mute
        elif parsed.intent == IntentType.TOGGLE_MUTE:
            self.spotify.toggle_mute()
            _, is_muted = self.spotify.get_volume()
            text = "Muted" if is_muted else "Unmuted"
            self._notify(text, CircleState.RESPONDING)

        # 12. Query Current Track Info
        elif parsed.intent == IntentType.WHAT_IS_PLAYING:
            track = self.spotify.get_current_track()
            if track and track.title:
                info = f"{track.title} by {track.artist}" if track.artist and track.artist != "Unknown" else track.title
                self._notify(f"Now playing {info}", CircleState.RESPONDING)
            else:
                self._notify("Nothing is currently playing", CircleState.RESPONDING)

        # 12b. Song Recognition (Shazam / acoustic fingerprinting / singing)
        elif parsed.intent == IntentType.RECOGNIZE_SONG:
            self._was_playing_before_wake = False
            prompt = "I'm listening, go ahead."
            self._notify(prompt, CircleState.PROCESSING)
            if self.enable_tts:
                self.voice_engine.mute_for(1.5)
                self.tts.speak(prompt, non_blocking=False)
            time.sleep(0.1)
            self._notify("Listening to your song...", CircleState.LISTENING)
            match = self.recognizer.recognize(duration_sec=7.0)
            if match and match.title:
                info = f"{match.title} by {match.artist}" if match.artist else match.title
                self._notify(f"Found {info}. Playing now.", CircleState.RESPONDING)
                self._mute_quickshell_audio(True)
                self.spotify.search_and_play(match.query)
            else:
                self._notify("Sorry, I couldn't recognize that song", CircleState.IDLE)

        # 12c. Funny / Easter Egg: Tell someone to shut up
        elif parsed.intent == IntentType.TELL_SHUT_UP:
            target = parsed.query or "Pragnay"
            msg = f"Shut up {target}"
            self._notify(msg, CircleState.RESPONDING)

        # 12d. Conversational: How are you
        elif parsed.intent == IntentType.HOW_ARE_YOU:
            msg = get_sassy_how_are_you_response(parsed.query)
            self._notify(msg, CircleState.RESPONDING)

        # 12d2. Conversational: Capabilities / Help
        elif parsed.intent == IntentType.HELP:
            msg = get_capabilities_summary()
            self._notify(msg, CircleState.RESPONDING)

        # 12e. Desktop Automation: Open Notepad
        elif parsed.intent == IntentType.OPEN_NOTEPAD:
            success = self.desktop.launch_notepad()
            msg = "Opening Notepad" if success else "Failed to open notepad"
            if success:
                self.context.record_turn(raw_transcript, parsed.intent.name, app="notepad", target_action="open")
            self._notify(msg, CircleState.RESPONDING if success else CircleState.IDLE)
            if not success:
                return False

        # 12f. Desktop Automation: Type Text (Single-shot)
        elif parsed.intent == IntentType.TYPE_TEXT:
            text = parsed.query or ""
            if text:
                logger.info("Single-shot typing text to active window: '%s'", text)
                self.desktop.type_text(text)
                self._notify(f"Typed: {text}", CircleState.RESPONDING, speak=False)
            else:
                self._notify("Nothing to type", CircleState.IDLE)

        # 12g. Desktop Automation: Start / Stop Continuous Dictation
        elif parsed.intent == IntentType.START_DICTATION:
            self.is_dictating = True
            self._last_dictation_time = time.monotonic()
            msg = "Dictation started. Speak freely, or say 'stop typing' when done."
            self._notify(msg, CircleState.RESPONDING)
            time.sleep(0.5)
            self.voice_engine._trigger_wake()

        elif parsed.intent == IntentType.STOP_DICTATION:
            self.is_dictating = False
            self._notify("Dictation stopped.", CircleState.RESPONDING)

        # 12h. Visual Screen Guidance, System, App, Window, Timer & Explicit Click Automation
        else:
            handled = self._dispatch_desktop_and_system_intent(
                parsed,
                raw_transcript,
                speak_default=True,
                arm_voice_confirm=True,
            )
            if handled is None:
                clar_msg = self._maybe_ask_clarification(raw_transcript, speak=True, arm_voice=True)
                if clar_msg is not None:
                    return True
                self._notify("Sorry, I didn't catch that", CircleState.IDLE)
                return False
            if not handled[0]:
                return False

        if parsed.intent not in (
            IntentType.RECALL_HISTORY,
            IntentType.UNKNOWN,
            IntentType.OPEN_NOTEPAD,
            IntentType.OPEN_APP,
            IntentType.OPEN_IN_CHROME,
            IntentType.OPEN_CONTEXT_LINK,
            IntentType.BROWSER_TAB,
            IntentType.WINDOW_ACTION,
            IntentType.FIND_ON_SCREEN,
            IntentType.CLICK_ON_SCREEN,
        ):
            self.context.record_turn(raw_transcript, parsed.intent.name)

        # Resume playback if music was active before wake word ducking
        if self._was_playing_before_wake:
            self._was_playing_before_wake = False
            if parsed.intent != IntentType.PAUSE:
                time.sleep(0.3)
                self.spotify.play()
        return True

    def execute_terminal_command(self, raw_command: str, _routine_depth: int = 0) -> Dict[str, Any]:
        """Execute a text command received over IPC (CLI) and return status payload."""
        if self.link is not None and (linked := self.link.handle(raw_command, local_cli=True)) is not None:
            if linked.get("confirmation_required"):
                with self._confirmation_lock:
                    self._pending_confirmation = None
                self._pending_clarification = None
            return {"status": "ok", **linked}
        if raw_command.casefold().split(" ", 1)[0] in {"link", "pair"} or (
            self.link is None and extract_device_target(raw_command)[0] is not None
        ):
            return {"status": "error", "message": "Enable Kestrel Link in config.json and restart Kestrel Desk."}
        logger.info("Executing terminal command: '%s'", raw_command)

        conf_res = self._try_consume_confirmation(raw_command, speak=True)
        if conf_res is not None:
            return {"status": "ok", "ok": conf_res[0], "message": conf_res[1], "intent": "CONFIRMATION", "track": None}
        clar_res = self._try_consume_clarification(raw_command, speak=True)
        if clar_res is not None:
            return {"status": "ok", "ok": clar_res[0], "message": clar_res[1], "intent": "CLARIFICATION", "track": None}

        ctx_click = self.context.resolve_click_target(raw_command)
        if ctx_click is not None:
            ok_click, status_msg = self._execute_context_click(ctx_click, speak=True, arm_voice_confirm=False)
            return {
                "status": "ok", "ok": ok_click, "message": status_msg, "intent": "CLICK_ON_SCREEN", "track": None,
                "confirmation_required": self._pending_confirmation is not None,
            }
        if self.context.is_anaphoric_click(raw_command):
            msg = "I don't have an active screen target highlighted right now. Ask me to find it first."
            self._notify(msg, CircleState.IDLE, speak=True)
            return {"status": "ok", "ok": False, "message": msg, "intent": "CLICK_ON_SCREEN", "track": None}

        if _routine_depth < 2:
            routine = self.memory.get_routine(raw_command)
            if routine is not None:
                logger.info("Expanding saved routine '%s' -> '%s'", routine.trigger, routine.command_chain)
                return self.execute_terminal_command(routine.command_chain, _routine_depth=_routine_depth + 1)

        resolved_full = self._resolve_command_text(raw_command)
        clar_early = self._maybe_ask_clarification(resolved_full, speak=True, arm_voice=False)
        if clar_early is not None:
            return {"status": "ok", "ok": True, "message": clar_early, "intent": "CLARIFICATION", "track": None}
        clauses = self._command_clauses(raw_command, resolved_full)
        if len(clauses) > 1:
            with self._chain_scope(clauses):
                last_msg = ""
                last_intent = "MULTI_STEP"
                for idx, clause in enumerate(clauses):
                    clause_resolved = self._resolve_command_text(clause)
                    res = self.execute_terminal_command(clause, _routine_depth=_routine_depth)
                    last_msg = res.get("message", last_msg)
                    last_intent = res.get("intent", last_intent)
                    if self._pending_confirmation is not None or self._pending_clarification is not None:
                        return res
                    if res.get("status") != "ok" or res.get("ok") is False:
                        return res
                    if idx + 1 < len(clauses):
                        p_clause = self.parser.parse(clause_resolved)
                        win_ok, win_err = self._verify_chain_window_ready(res.get("intent", ""), p_clause.query)
                        if not win_ok and win_err:
                            self._notify(win_err, CircleState.IDLE, speak=True)
                            return {"status": "ok", "ok": False, "message": win_err, "intent": last_intent, "track": None}
                return {"status": "ok", "ok": True, "message": last_msg, "intent": last_intent, "track": None}

        parsed: ParsedIntent = self.parser.parse(resolved_full)
        logger.info("Terminal parsed intent: %s (query=%s, value=%s)", parsed.intent.name, parsed.query, parsed.value)

        status_msg = ""
        step_ok = True
        track_info = None

        if parsed.intent == IntentType.SEARCH_AND_PLAY and parsed.query:
            self._was_playing_before_wake = False
            status_msg = f"Playing {parsed.query}"
            self._notify(status_msg, CircleState.RESPONDING, speak=False)
            self.spotify.search_and_play(parsed.query)

        elif parsed.intent == IntentType.PLAY_ARTIST and parsed.query:
            self._was_playing_before_wake = False
            status_msg = f"Playing songs by {parsed.query.title()}"
            self._notify(status_msg, CircleState.RESPONDING, speak=False)
            self.spotify.play_artist(parsed.query)

        elif parsed.intent == IntentType.PLAY_PLAYLIST and parsed.query:
            self._was_playing_before_wake = False
            if parsed.query.lower() in ("random_personal", "my_playlists", "any_personal"):
                success, name = self.spotify.play_random_personal_playlist()
                status_msg = f"Playing your {name} playlist" if name else "Playing from your playlists"
            else:
                status_msg = f"Playing playlist {parsed.query}"
                self.spotify.search_and_play_playlist(parsed.query)
            self._notify(status_msg, CircleState.RESPONDING, speak=False)

        elif parsed.intent == IntentType.PLAY_RANDOM_MUSIC:
            self._was_playing_before_wake = False
            lang = parsed.query or "auto"
            name, resolved_lang = self.spotify.play_random_music(language=lang)
            status_msg = f"Playing {name}" if name else f"Playing {resolved_lang} music"
            self._notify(status_msg, CircleState.RESPONDING, speak=False)

        elif parsed.intent == IntentType.PLAY:
            self._was_playing_before_wake = False
            status_msg = "Resuming Spotify"
            self._notify(status_msg, CircleState.RESPONDING, speak=False)
            self.spotify.play()

        elif parsed.intent == IntentType.PAUSE:
            self._was_playing_before_wake = False
            status_msg = "Paused"
            self._notify(status_msg, CircleState.RESPONDING, speak=False)
            self.spotify.pause()

        elif parsed.intent == IntentType.NEXT:
            status_msg = "Next track"
            self._notify(status_msg, CircleState.RESPONDING, speak=False)
            self.spotify.next()

        elif parsed.intent == IntentType.PREVIOUS:
            status_msg = "Previous track"
            self._notify(status_msg, CircleState.RESPONDING, speak=False)
            self.spotify.previous()

        elif parsed.intent in (IntentType.MUTE, IntentType.UNMUTE, IntentType.TOGGLE_MUTE):
            muted = parsed.intent == IntentType.MUTE
            if parsed.intent == IntentType.TOGGLE_MUTE:
                step_ok = self.spotify.toggle_mute()
                _, muted = self.spotify.get_volume()
            else:
                step_ok = self.spotify.set_mute(muted)
            status_msg = ("Muted" if muted else "Unmuted") if step_ok else "Could not change audio mute."
            self._notify(status_msg, CircleState.RESPONDING if step_ok else CircleState.IDLE, speak=False)

        elif parsed.intent in (IntentType.NEXT_VIDEO, IntentType.PREVIOUS_VIDEO):
            go_forward = parsed.intent == IntentType.NEXT_VIDEO
            step_ok = self.spotify.video_next() if go_forward else self.spotify.video_previous()
            status_msg = ("Next video" if go_forward else "Previous video") if step_ok else "Could not switch videos."
            self._notify(status_msg, CircleState.RESPONDING if step_ok else CircleState.IDLE, speak=False)

        elif parsed.intent in (IntentType.NEXT_PLAYLIST, IntentType.PREVIOUS_PLAYLIST):
            if parsed.intent == IntentType.NEXT_PLAYLIST:
                name = self.spotify.play_next_playlist()
            else:
                name = self.spotify.play_previous_playlist()
            step_ok = bool(name)
            status_msg = f"Playing {name}" if name else "Could not switch playlists."
            self._notify(status_msg, CircleState.RESPONDING if step_ok else CircleState.IDLE, speak=False)

        elif parsed.intent == IntentType.PLAY_SOMETHING_ELSE:
            self._was_playing_before_wake = False
            step_ok, status_msg = self.spotify.play_something_else()
            self._notify(status_msg, CircleState.RESPONDING if step_ok else CircleState.IDLE, speak=False)

        elif parsed.intent == IntentType.VOLUME_UP:
            step = parsed.value or 10
            self.spotify.volume_up(step)
            vol, _ = self.spotify.get_volume()
            status_msg = f"Volume {int(vol * 100)}%"
            self._notify(status_msg, CircleState.RESPONDING, speak=False)

        elif parsed.intent == IntentType.VOLUME_DOWN:
            step = parsed.value or 10
            self.spotify.volume_down(step)
            vol, _ = self.spotify.get_volume()
            status_msg = f"Volume {int(vol * 100)}%"
            self._notify(status_msg, CircleState.RESPONDING, speak=False)

        elif parsed.intent == IntentType.SET_VOLUME and parsed.value is not None:
            self.spotify.set_volume(parsed.value)
            status_msg = f"Volume {parsed.value}%"
            self._notify(status_msg, CircleState.RESPONDING, speak=False)

        elif parsed.intent == IntentType.WHAT_IS_PLAYING:
            track = self.spotify.get_current_track()
            if track and track.title:
                status_msg = f"{track.title} by {track.artist}" if track.artist and track.artist != "Unknown" else track.title
                track_info = {"title": track.title, "artist": track.artist, "album": track.album, "uri": track.uri}
            else:
                status_msg = "Nothing is currently playing"
            self._notify(status_msg, CircleState.RESPONDING, speak=False)

        elif parsed.intent == IntentType.TELL_SHUT_UP:
            target = parsed.query or "Pragnay"
            status_msg = f"Shut up {target}"
            self._notify(status_msg, CircleState.RESPONDING, speak=True)

        elif parsed.intent == IntentType.HOW_ARE_YOU:
            status_msg = get_sassy_how_are_you_response(parsed.query)
            self._notify(status_msg, CircleState.RESPONDING, speak=True)

        elif parsed.intent == IntentType.HELP:
            status_msg = get_capabilities_summary()
            self._notify(status_msg, CircleState.RESPONDING, speak=True)

        elif parsed.intent == IntentType.OPEN_NOTEPAD:
            success = self.desktop.launch_notepad()
            step_ok = bool(success)
            status_msg = "Opening Notepad" if success else "Failed to open notepad"
            if success:
                self.context.record_turn(raw_command, parsed.intent.name, app="notepad", target_action="open")
            self._notify(status_msg, CircleState.RESPONDING if success else CircleState.IDLE, speak=False)

        elif parsed.intent == IntentType.TYPE_TEXT:
            text = parsed.query or ""
            if text:
                step_ok = self.desktop.type_text(text)
                status_msg = f"Typed: {text}" if step_ok else "Could not type into the active window."
            else:
                step_ok = False
                status_msg = "Nothing to type"
            self._notify(status_msg, CircleState.RESPONDING if step_ok else CircleState.IDLE, speak=False)

        elif parsed.intent == IntentType.START_DICTATION:
            self.is_dictating = True
            self._last_dictation_time = time.monotonic()
            status_msg = "Dictation started"
            self._notify(status_msg, CircleState.RESPONDING, speak=False)
            self.voice_engine._trigger_wake()

        elif parsed.intent == IntentType.STOP_DICTATION:
            self.is_dictating = False
            status_msg = "Dictation stopped"
            self._notify(status_msg, CircleState.RESPONDING, speak=False)

        else:
            handled = self._dispatch_desktop_and_system_intent(
                parsed,
                raw_command,
                speak_default=True,
                arm_voice_confirm=False,
            )
            if handled is None:
                clar_msg = self._maybe_ask_clarification(raw_command, speak=True, arm_voice=False)
                if clar_msg is not None:
                    return {"status": "ok", "ok": True, "message": clar_msg, "intent": "CLARIFICATION", "track": None}
                status_msg = f"Command not recognized: {raw_command}"
                return {"status": "error", "ok": False, "message": status_msg, "intent": parsed.intent.name}
            step_ok, status_msg = handled

        time.sleep(0.2)
        if step_ok and parsed.intent not in (
            IntentType.RECALL_HISTORY,
            IntentType.UNKNOWN,
            IntentType.OPEN_NOTEPAD,
            IntentType.OPEN_APP,
            IntentType.OPEN_IN_CHROME,
            IntentType.OPEN_CONTEXT_LINK,
            IntentType.BROWSER_TAB,
            IntentType.WINDOW_ACTION,
            IntentType.FIND_ON_SCREEN,
            IntentType.CLICK_ON_SCREEN,
        ):
            self.context.record_turn(raw_command, parsed.intent.name)
        curr = self.spotify.get_current_track()
        if curr and curr.title:
            track_info = {"title": curr.title, "artist": curr.artist, "album": curr.album, "uri": curr.uri}

        return {
            "status": "ok",
            "ok": step_ok,
            "message": status_msg,
            "intent": parsed.intent.name,
            "track": track_info,
            "confirmation_required": self._pending_confirmation is not None,
        }

    def _get_alexa_emblem_origin(self) -> tuple[int, int]:
        """Compute screen (x, y) center of the Alexa emblem for pointer ray origin."""
        app = QApplication.instance()
        screen = app.primaryScreen() if app else None
        geometry = screen.geometry() if screen else None

        # KWin anchors the overlay 40 px from the top. The circle is 37 px below its top edge.
        default_x = geometry.x() + geometry.width() // 2 if geometry else 960
        default_y = geometry.y() + 77 if geometry else 77

        # On Wayland, Qt clients may report (0, 0) or pre-rule coordinates; trust the pinned KWin geometry.
        platform = app.platformName().lower() if app else ""
        if "wayland" in platform:
            return (default_x, default_y)

        if self.widget is not None:
            try:
                wx = int(self.widget.x())
                wy = int(self.widget.y())
                if wx != 0 or wy != 0:
                    circle = getattr(self.widget, "circle", None)
                    if circle is not None:
                        cx = wx + int(circle.x()) + int(circle.width()) // 2
                        cy = wy + int(circle.y()) + int(circle.height()) // 2
                        if cx > 0 and cy > 0:
                            return (cx, cy)
                    return (wx + 130, wy + 37)
            except Exception:
                pass

        return (default_x, default_y)

    def _handle_find_on_screen(self, query: str, speak: bool = True) -> tuple[bool, str]:
        """Locate UI element requested by `query` and trigger animated shaky pointer."""
        self.context.clear_screen_target()
        location = self.screen_locator.locate(query, bring_to_front=True)
        if not location.found:
            msg = location.speech or f"I couldn't find that on your screen."
            self._notify(msg, CircleState.IDLE, speak=speak)
            return False, msg

        origin = self._get_alexa_emblem_origin()
        win_box = (
            f"({location.window.x:.0f},{location.window.y:.0f},{location.window.width:.0f}x{location.window.height:.0f})"
            if location.window is not None
            else "none"
        )
        logger.info(
            "Pointer resolved: query=%r -> target=(%d,%d) origin=%s win=%s app=%s id=%s",
            query,
            location.x,
            location.y,
            origin,
            win_box,
            location.target_app,
            location.window.internal_id if location.window is not None else "",
        )
        if self.pointer_overlay is not None:
            target_win_id = location.window.internal_id if location.window is not None else ""
            if target_win_id:
                self.pointer_overlay.point_to(
                    origin,
                    (location.x, location.y),
                    label=location.description,
                    target_window_id=target_win_id,
                )
            else:
                self.pointer_overlay.point_to(
                    origin,
                    (location.x, location.y),
                    label=location.description,
                )

        msg = location.speech or location.description
        self.context.record_turn(
            raw_text=query,
            intent_name=IntentType.FIND_ON_SCREEN.name,
            app=location.target_app.lower() if location.target_app else None,
            window_id=location.window.internal_id if location.window is not None else None,
            target_action=location.action,
            target_point=(location.x, location.y),
            target_label=location.description,
        )
        self._notify(msg, CircleState.RESPONDING, speak=speak)
        return True, msg

    def _on_timer_expired(self, entry: TimerEntry) -> None:
        """Announce expired countdown timer via chime, overlay, and TTS."""
        dur = format_duration_speech(entry.duration_sec)
        if entry.label:
            msg = f"Time's up! Your {entry.label} timer is finished."
        else:
            msg = f"Time's up! Your {dur} timer is finished."
        try:
            self.voice_engine.play_chime()
        except Exception:
            pass
        self._notify(msg, CircleState.RESPONDING, speak=True)

    def _on_reminder_due(self, message: str) -> None:
        speak = self.voice_engine.is_wake_word_enabled and self._notes_session is None
        if speak:
            try:
                self.voice_engine.play_chime()
            except Exception:
                pass
        self._notify(message, CircleState.RESPONDING, speak=speak, local_only=True)
        if self.tray is not None:
            try:
                self.tray.show_message("Kestrel Desk Reminder", message, 8000)
            except Exception:
                pass

    def _execute_terminal_cli(self, cmd_text: str, instance_index: int = 0) -> Tuple[bool, str]:
        """Focus the requested terminal window, verify focus, type CLI command, and press Enter."""
        tracked = self._recent_window_ids.get("terminal", [])
        win_id = tracked[instance_index] if 0 <= instance_index < len(tracked) else None
        ok_focus, focus_msg = self.system.window_action(
            "focus", "terminal", instance_index=instance_index, window_id=win_id
        )
        if not ok_focus:
            return False, focus_msg
        ok_ready, _ = self.system.wait_for_window("terminal", timeout_sec=1.5, require_active=True)
        if not ok_ready:
            return False, "Terminal window did not come into focus."
        if not self.desktop.type_text(cmd_text, append_space=False):
            return False, f"Could not type '{cmd_text}' into terminal."
        self.desktop.press_key("enter")
        return True, f"Running {cmd_text} in terminal."

    def _verify_chain_window_ready(self, intent_name: str, app_hint: Optional[str]) -> Tuple[bool, Optional[str]]:
        """Wait for launched or focused window before running dependent chained steps."""
        if intent_name not in ("OPEN_NOTEPAD", "OPEN_APP", "OPEN_IN_CHROME", "WINDOW_ACTION"):
            return True, None
        if intent_name == "WINDOW_ACTION":
            if not app_hint or not any(app_hint.startswith(p) for p in ("focus:", "restore:", "maximize:", "snap_")):
                return True, None
            target = app_hint.split(":", 1)[1] or self.context.get_snapshot().get("active_app")
        elif intent_name == "OPEN_NOTEPAD":
            target = "notepad"
        elif intent_name == "OPEN_IN_CHROME":
            target = "chrome"
        else:
            target = app_hint or self.context.get_snapshot().get("active_app")

        timeout = 6.0 if intent_name == "OPEN_IN_CHROME" and self._is_meet_site(app_hint) else 2.0
        ok_win, _ = self.system.wait_for_window(target, timeout_sec=timeout, require_active=True)
        if not ok_win:
            label = target or "target window"
            return False, f"Opened {label}, but its window did not come into focus."
        return True, None

    @staticmethod
    def _is_meet_site(query: Optional[str]) -> bool:
        url = chrome_url(query or "")
        return bool(url and urlsplit(url).hostname == "meet.google.com")

    def _resolve_command_text(self, text: str) -> str:
        if self.context.is_chrome_reference(text):
            return text.strip()
        return self.context.resolve_text(text)

    def _command_clauses(self, raw: str, resolved: str) -> List[str]:
        clauses = self.parser.split_chained_commands(raw)
        if len(clauses) > 1 or raw.strip() == resolved:
            return clauses
        return self.parser.split_chained_commands(resolved)

    @contextmanager
    def _chain_scope(self, clauses: list[str]):
        """Keep a meeting sequence local to the voice or IPC command that started it."""
        previous = getattr(self._chain_context, "meet", None)
        if previous is None:
            parsed = [self.parser.parse(clause, allow_song_fallback=False) for clause in clauses]
            if any(
                item.intent == IntentType.MEET_CONTROL
                or item.intent == IntentType.OPEN_IN_CHROME and self._is_meet_site(item.query)
                or item.intent == IntentType.PASTE_COPIED and item.query == "meet"
                for item in parsed
            ):
                self._chain_context.meet = MeetSequence()
        try:
            yield
        finally:
            self._chain_context.meet = previous

    def _run_chained_voice_commands(self, clauses: list[str], _routine_depth: int = 0) -> None:
        """Execute multi-clause spoken instructions sequentially, pausing on confirmation or failure."""
        with self._chain_scope(clauses):
            for idx, clause in enumerate(clauses):
                clause_resolved = self._resolve_command_text(clause)
                ok = self.process_command(clause, _routine_depth=_routine_depth)
                if not ok or self._pending_confirmation is not None or self._pending_clarification is not None:
                    break
                if idx + 1 < len(clauses):
                    p = self.parser.parse(clause_resolved)
                    win_ok, win_err = self._verify_chain_window_ready(p.intent.name, p.query)
                    if not win_ok:
                        if win_err:
                            self._notify(win_err, CircleState.IDLE, speak=True)
                        break

    def _try_consume_confirmation(self, raw_text: str, speak: bool = True) -> Optional[Tuple[bool, str]]:
        """Consume the pending confirmation once across voice and CLI."""
        with self._confirmation_lock:
            pending = self._pending_confirmation
            self._pending_confirmation = None
        if pending is None:
            return None

        verdict = parse_confirmation_reply(raw_text)
        if time.monotonic() > pending.expires_at:
            if verdict is None and self.parser.normalize(raw_text) != pending.affirmative:
                return None
            msg = "That confirmation expired. Ask me again."
            self._notify(msg, CircleState.IDLE, speak=speak, local_only=pending.local_only)
            return False, msg
        if pending.affirmative and verdict is not False:
            if self.parser.normalize(raw_text) == pending.affirmative:
                verdict = True
            elif verdict is True:
                with self._confirmation_lock:
                    if self._pending_confirmation is None:
                        self._pending_confirmation = pending
                self._notify(pending.description, CircleState.RESPONDING, speak=speak, local_only=pending.local_only)
                return False, pending.description
        if verdict is None:
            return None
        ok, msg = pending.callback() if verdict else (False, "Cancelled.")
        self._notify(
            msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak, local_only=pending.local_only,
        )
        return ok, msg

    def _arm_clarification(
        self, kind: str, prompt_msg: str, template: str, speak: bool, arm_voice: bool, *,
        screen_snapshot: Optional[ScreenSnapshot] = None,
        choices: Tuple[ClarificationChoice, ...] = (),
    ) -> str:
        """Store a rare missing-slot clarification question for 12s and optionally re-arm mic."""
        pending = PendingClarification(
            kind=kind,
            prompt=prompt_msg,
            template=template,
            expires_at=time.monotonic() + 12.0,
            screen_snapshot=screen_snapshot,
            choices=choices,
        )
        with self._confirmation_lock:
            self._pending_clarification = pending
        local_only = screen_snapshot is not None or bool(choices)
        self._notify(prompt_msg, CircleState.RESPONDING, speak=speak, local_only=local_only, duration=12.0)
        if arm_voice:
            def _rearm() -> None:
                time.sleep(1.1)
                if local_only:
                    while self._pending_clarification is pending and self.tts.is_speaking() is True:
                        time.sleep(0.1)
                    pending.expires_at = time.monotonic() + 12.0
                if self._pending_clarification is pending:
                    self.voice_engine._trigger_wake()
            threading.Thread(target=_rearm, daemon=True).start()
        return prompt_msg

    def _ask_choices(self, question: str, choices: Tuple[ClarificationChoice, ...], speak: bool, arm_voice: bool) -> str:
        prompt = format_choices(question, [choice.label for choice in choices])
        return self._arm_clarification("choice", prompt, "", speak, arm_voice, choices=choices)

    def _maybe_ask_clarification(self, raw_text: str, speak: bool, arm_voice: bool) -> Optional[str]:
        """Ask a concise follow-up question in rare cases where a single required slot is missing."""
        norm = self.parser.normalize(raw_text)
        if not norm:
            return None
        if re.match(r"^(?:set|start|create)\s+(?:a\s+)?timer$|^timer$", norm):
            return self._arm_clarification("timer_duration", "For how long?", "set timer for {slot}", speak, arm_voice)
        return None

    def _try_consume_clarification(
        self, raw_text: str, speak: bool = True, arm_voice: bool = False,
    ) -> Optional[Tuple[bool, str]]:
        """Consume user reply to a pending clarification question, or clear if unrelated."""
        with self._confirmation_lock:
            pending = self._pending_clarification
            self._pending_clarification = None
        if pending is None:
            return None
        verdict = parse_confirmation_reply(raw_text)
        reply = self.parser.normalize(raw_text)
        aliases = [choice.aliases for choice in pending.choices]
        index = choice_index(reply, aliases)
        is_choice_reply = bool(aliases) and looks_like_choice(reply, aliases)
        if time.monotonic() > pending.expires_at:
            if pending.choices and (is_choice_reply or verdict is not None):
                msg = "That choice expired. Ask me again."
                self._notify(msg, CircleState.IDLE, speak=speak, local_only=True)
                return False, msg
            return None

        if verdict is False:
            msg = "Cancelled."
            self._notify(msg, CircleState.IDLE, speak=speak)
            return False, msg

        if pending.choices:
            if index is None:
                if verdict is True or is_choice_reply:
                    with self._confirmation_lock:
                        if self._pending_clarification is None:
                            self._pending_clarification = pending
                    self._notify(pending.prompt, CircleState.RESPONDING, speak=speak, local_only=True)
                    return True, pending.prompt
                return None
            ok, msg = pending.choices[index].callback()
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak, local_only=True)
            return ok, msg

        if pending.screen_snapshot is not None:
            if self._is_screen_locked():
                return False, "Unlock the screen first to continue reading it."
            normalized = self.parser.normalize(raw_text)
            parsed = self.parser.parse(raw_text, allow_song_fallback=False)
            mode = None
            if re.fullmatch(r"(?:a )?(?:quick )?summary|summari[sz]e(?: it)?", normalized):
                mode = "summary"
            elif re.fullmatch(r"(?:read(?: out)? )?(?:everything|all(?: of it| the text)?)(?: read out)?", normalized):
                mode = "full"
            elif parsed.intent == IntentType.READ_SCREEN and parsed.screen_mode in ("summary", "full", "targeted"):
                mode = parsed.screen_mode
            elif parsed.intent in (IntentType.UNKNOWN, IntentType.WEB_SEARCH) or re.fullmatch(
                r"(?:(?:just|only|show(?: me)?|read|find) )*(?:the |any )?(?:errors?|links?|warnings?|urls?)", normalized,
            ):
                mode = "targeted"
            if mode:
                ok, msg = self.screen_reader.answer_question(raw_text, mode=mode, snapshot=pending.screen_snapshot)
                self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak, local_only=True)
                return ok, msg
            return None

        if pending.kind == "timer_duration":
            secs = parse_duration_seconds(raw_text)
            if secs:
                ok, msg, _ = self.timers.set_timer(secs)
                self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak)
                return ok, msg

        if pending.kind == "window_app":
            clean_app = self.parser.normalize(raw_text)
            if clean_app and len(clean_app.split()) <= 3 and self.parser.parse(raw_text, allow_song_fallback=False).intent == IntentType.UNKNOWN:
                return self._handle_window_action(pending.template, clean_app, raw_text, speak, arm_voice)

        return None

    def _arm_confirmation(
        self,
        prompt_msg: str,
        callback: Callable[[], Tuple[bool, str]],
        speak: bool,
        arm_voice: bool,
        *,
        local_only: bool = False,
        affirmative: Optional[str] = None,
    ) -> str:
        """Store a deferred action for ten seconds and optionally re-arm voice."""
        pending = PendingConfirmation(
            description=prompt_msg,
            callback=callback,
            expires_at=time.monotonic() + 10.0,
            local_only=local_only,
            affirmative=affirmative,
        )
        with self._confirmation_lock:
            self._pending_confirmation = pending
        self._notify(prompt_msg, CircleState.RESPONDING, speak=speak, local_only=local_only, duration=10.0)
        if arm_voice:
            def _rearm() -> None:
                time.sleep(1.3)
                if local_only:
                    while self._pending_confirmation is pending and self.tts.is_speaking() is True:
                        time.sleep(0.1)
                    pending.expires_at = time.monotonic() + 10.0
                if self._pending_confirmation is pending:
                    self.voice_engine._trigger_wake()
            threading.Thread(target=_rearm, daemon=True).start()
        return prompt_msg

    def _execute_context_click(
        self,
        ctx_click: Dict[str, Any],
        speak: bool,
        arm_voice_confirm: bool,
    ) -> Tuple[bool, str]:
        """Read back a contextual click and bind it to the highlighted control."""
        tx, ty = ctx_click["point"]
        label = ctx_click["label"]
        action = ctx_click["action"]

        if self.pointer_overlay is not None:
            self.pointer_overlay.point_to(
                self._get_alexa_emblem_origin(),
                (tx, ty),
                label=label,
                target_window_id=ctx_click.get("window_id") or "",
            )

        return True, self._arm_confirmation(
            format_readback(f"click {label}"),
            lambda: self._click_verified_target(
                ctx_click["query"], tx, ty, label, action, ctx_click.get("window_id") or "",
            ),
            speak=speak,
            arm_voice=arm_voice_confirm,
            local_only=True,
        )

    def _click_verified_target(
        self, query: str, x: int, y: int, label: str, action: str, window_id: str,
    ) -> Tuple[bool, str]:
        if self._is_screen_locked():
            return False, "Unlock the screen to click the control."
        location = self.screen_locator.locate(query, bring_to_front=False)
        current_id = location.window.internal_id if location.window else ""
        if (
            not location.found or current_id != window_id
            or (location.x, location.y, location.description, location.action) != (x, y, label, action)
        ):
            return False, "That screen control changed. Ask me to find it again."
        if window_id:
            front = window_at_point(x, y, self.screen_locator._window_lister())
            if front is None or front.internal_id != window_id:
                return False, "That screen control is covered or its window moved."
        return self._perform_click_action(x, y, label)

    def _perform_click_action(self, x: int, y: int, label: str) -> Tuple[bool, str]:
        ok = self.desktop.click_at(x, y, button="left", clicks=1)
        return ok, f"Clicked {label}." if ok else f"Could not click {label}."

    def _apply_browser_result(self, command: BrowserTabCommand, result: BrowserResult, raw_text: str) -> Tuple[bool, str]:
        if result.location is not None and self.pointer_overlay is not None:
            location = result.location
            self.pointer_overlay.point_to(
                self._get_alexa_emblem_origin(), (location.x, location.y),
                label=location.description, target_window_id=location.window.internal_id if location.window else "",
            )
        if result.ok and command.action in ("switch", "current", "new"):
            self.context.record_turn(raw_text, IntentType.BROWSER_TAB.name, app="chrome", target_action="chrome_tab")
        return result.ok, result.message

    def _handle_browser_tab(
        self, command: BrowserTabCommand, raw_text: str, speak: bool, arm_voice: bool,
    ) -> Tuple[bool, str]:
        self.context.clear_screen_target()
        result = self.browser_tabs.execute(command)
        if result.close_request is not None:
            request = result.close_request
            return True, self._arm_confirmation(
                result.message,
                lambda: self.browser_tabs.confirm_close(request, from_terminal=not arm_voice),
                speak, arm_voice, local_only=True,
            )
        if result.choices:
            def choose(choice) -> Tuple[bool, str]:
                selected = self.browser_tabs.choose(command, choice, from_terminal=not arm_voice)
                return self._apply_browser_result(command, selected, raw_text)

            choices = tuple(
                ClarificationChoice(
                    f"{choice.title or 'untitled'} tab"
                    + (f", tab number {choice.position}" if sum(item.title == choice.title for item in result.choices) > 1 else ""),
                    (choice.title, f"{choice.title} tab", f"tab number {choice.position}"),
                    lambda choice=choice: choose(choice),
                )
                for choice in result.choices
            )
            question = "Which tab should I point out?" if command.guide else (
                "Which Chrome tab should I close?" if command.action == "close" else "Which Chrome tab should I switch to?"
            )
            return True, self._ask_choices(question, choices, speak, arm_voice)
        ok, msg = self._apply_browser_result(command, result, raw_text)
        is_private_tab_text = command.action in {"list", "current"} or bool(result.close_request)
        self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak, local_only=is_private_tab_text)
        return ok, msg

    def _handle_window_action(self, action: str, app: str, raw_text: str, speak: bool, arm_voice: bool) -> Tuple[bool, str]:
        snapshot = self.context.get_snapshot()
        target_app = app or snapshot.get("active_app")
        window_id = None
        normalized = self.parser.normalize(raw_text)
        if app == "previous window":
            target_app = None
            self.screen_reader.record_window_change()
            ids = list(dict.fromkeys(snap.window_id for snap in reversed(self.screen_reader.recent_snapshots()) if snap.window_id))
            if len(ids) < 2:
                msg = "I couldn't verify the previous window."
                self._notify(msg, CircleState.IDLE, speak=speak)
                return False, msg
            window_id = ids[1]
        elif action == "close" and re.fullmatch(r"(?:close|shut|exit) (?:it|that(?: window)?|the same window)", normalized):
            window_id = snapshot.get("active_window_id")
            target_app = snapshot.get("active_app")
            if not window_id and not target_app:
                msg = "Which window should I close?"
                return True, self._arm_clarification("window_app", msg, action, speak, arm_voice)
        elif action == "close" and normalized in ("close this window", "close the current window"):
            target_app = None
        if not target_app and action in ("minimize", "maximize", "restore", "focus", "snap_left", "snap_right"):
            return True, self._arm_clarification("window_app", "Which app or window?", action, speak, arm_voice)

        candidates = tuple(self.system.window_candidates(target_app, window_id=window_id))
        verb = "switch to" if action == "focus" else action.replace("_", " ")

        def title(window: WindowInfo) -> str:
            return window.caption[:100] or window.resource_class or target_app or "untitled window"

        def apply(window: WindowInfo) -> Tuple[bool, str]:
            if self._is_screen_locked():
                return False, "Unlock the screen first to control that window."
            ok, msg = self.system.act_on_window(action, window)
            if ok:
                self.context.record_turn(
                    raw_text, IntentType.WINDOW_ACTION.name, app=target_app or window.resource_class,
                    window_id=window.internal_id, target_action=action,
                )
            return ok, msg

        if len(candidates) > 1:
            choices = tuple(
                ClarificationChoice(
                    title(window) + (f", window {i}" if sum(title(w) == title(window) for w in candidates) > 1 else ""),
                    (title(window), f"{title(window)} window", f"window {i}"),
                    lambda window=window: apply(window),
                )
                for i, window in enumerate(candidates, 1)
            )
            return True, self._ask_choices(f"Which window should I {verb}?", choices, speak, arm_voice)
        if action == "close":
            if candidates:
                window = candidates[0]
                return True, self._arm_confirmation(
                    format_readback(f"close the window {title(window)}"), lambda: apply(window),
                    speak, arm_voice, local_only=True,
                )
            ok, msg = False, f"I couldn't verify the {target_app or 'selected'} window to close."
        else:
            ok, msg = self.system.window_action(action, target_app)
            if ok:
                self.context.record_turn(
                    raw_text, IntentType.WINDOW_ACTION.name, app=target_app or msg.split()[-1].rstrip(".").lower(),
                    window_id=candidates[0].internal_id if candidates else None, target_action=action,
                )
        self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak)
        return ok, msg

    def _handle_reminder_cancel(self, target: str, speak: bool, arm_voice: bool) -> Tuple[bool, str]:
        inferred = target in ("that reminder", "previous reminder")
        if inferred:
            reminder_id = self.context.recent_reminder(previous=target == "previous reminder")
            target = str(reminder_id) if reminder_id is not None else ""
        exact, matches = self.reminders.cancellation_matches(target)
        if len(matches) > 1:
            labels = self.reminders.cancellation_choices(matches)
            choices = tuple(
                ClarificationChoice(label, aliases, lambda entry=entry: self.reminders.cancel(str(entry.id)))
                for entry, (label, aliases) in zip(matches, labels)
            )
            return True, self._ask_choices("Which reminder should I cancel?", choices, speak, arm_voice)
        if not matches:
            ok, msg = False, "I couldn't find that pending reminder. Give me its label or number."
        else:
            entry = matches[0]
            if inferred or not exact:
                return True, self._arm_confirmation(
                    format_readback(f"cancel {self.reminders.cancellation_label(entry)}"),
                    lambda: self.reminders.cancel(str(entry.id)), speak, arm_voice, local_only=True,
                )
            ok, msg = self.reminders.cancel(str(entry.id))
        self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak, local_only=True)
        return ok, msg

    def _handle_click_on_screen(self, query: str, speak: bool, arm_voice_confirm: bool) -> Tuple[bool, str]:
        """Locate UI target, show shaky ray first, and click or request confirmation if risky."""
        self.context.clear_screen_target()
        location = self.screen_locator.locate(query, bring_to_front=True)
        if not location.found:
            msg = location.speech or "I couldn't find that target on your screen."
            self._notify(msg, CircleState.IDLE, speak=speak)
            return False, msg

        origin = self._get_alexa_emblem_origin()
        target_win_id = location.window.internal_id if location.window is not None else ""
        if self.pointer_overlay is not None:
            self.pointer_overlay.point_to(
                origin,
                (location.x, location.y),
                label=location.description,
                target_window_id=target_win_id,
            )

        self.context.record_turn(
            raw_text=query,
            intent_name=IntentType.CLICK_ON_SCREEN.name,
            app=location.target_app.lower() if location.target_app else None,
            window_id=target_win_id or None,
            target_action=location.action,
            target_point=(location.x, location.y),
            target_label=location.description,
        )

        if is_risky_target(location.action, label=location.description, raw_query=query):
            msg = self._arm_confirmation(
                format_readback(f"click {location.description}"),
                lambda: self._click_verified_target(
                    query, location.x, location.y, location.description, location.action, target_win_id,
                ),
                speak=speak,
                arm_voice=arm_voice_confirm,
            )
            return True, msg

        time.sleep(0.32)
        ok, msg = self._perform_click_action(location.x, location.y, location.description)
        self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak)
        return ok, msg

    def _dispatch_desktop_and_system_intent(
        self,
        parsed: ParsedIntent,
        raw_text: str,
        speak_default: bool,
        arm_voice_confirm: bool,
    ) -> Optional[Tuple[bool, str]]:
        source = "voice" if arm_voice_confirm else "terminal"
        shared = self.command_router.shared_action(parsed, source)
        if shared is not None:
            self._notify(shared.message, CircleState.RESPONDING if shared.ok else CircleState.IDLE, speak=speak_default)
            return shared.ok, shared.message
        result = self.command_router.dispatch_platform(parsed, source, parsed_intent=parsed, raw_text=raw_text, speak=speak_default)
        return (result.ok, result.message) if result is not None else None

    def _dispatch_linux_intent(
        self,
        parsed: ParsedIntent,
        raw_text: str,
        speak_default: bool,
        arm_voice_confirm: bool,
    ) -> Optional[Tuple[bool, str]]:
        if parsed.intent == IntentType.START_NOTES:
            return self._start_notes()
        if parsed.intent == IntentType.STOP_NOTES:
            return self._stop_notes(speak_default)
        """Shared dispatcher for screen pointer, system controls, window actions, timers, and clicks."""
        if parsed.intent == IntentType.FIND_ON_SCREEN:
            return self._handle_find_on_screen(parsed.query or raw_text, speak=True)

        if parsed.intent == IntentType.READ_SCREEN:
            return self._handle_read_screen(
                parsed.query or raw_text, parsed.screen_mode or "generic", speak=speak_default, arm_voice=arm_voice_confirm,
            )

        if parsed.intent == IntentType.CHECK_LINK_SAFETY:
            return self._handle_check_link_safety(
                parsed.query or raw_text, speak=speak_default, inspect_redirects=parsed.screen_mode == "redirects",
            )

        if parsed.intent == IntentType.OPEN_CONTEXT_LINK:
            return self._handle_open_context_link(parsed.query or raw_text, speak=speak_default, arm_voice=arm_voice_confirm)

        if parsed.intent in (IntentType.PASTE_COPIED, IntentType.MEET_CONTROL):
            return self._handle_meet_or_paste(parsed, speak=speak_default, arm_voice=arm_voice_confirm)

        if parsed.intent == IntentType.CLICK_ON_SCREEN:
            return self._handle_click_on_screen(
                parsed.query or raw_text,
                speak=speak_default,
                arm_voice_confirm=arm_voice_confirm,
            )

        if parsed.intent == IntentType.BROWSER_TAB and parsed.browser_tab:
            return self._handle_browser_tab(parsed.browser_tab, raw_text, speak_default, arm_voice_confirm)

        if parsed.intent == IntentType.OPEN_APP and parsed.query:
            count = parsed.value or 1
            if count > 1:
                ok, msg, wins = self.system.open_app_instances(parsed.query, count=count)
                if ok and wins:
                    self._recent_window_ids[parsed.query.lower()] = [w.internal_id for w in wins if w.internal_id]
            else:
                ok, msg = self.system.open_app(parsed.query)
            if ok:
                self.context.record_turn(
                    raw_text,
                    parsed.intent.name,
                    app=parsed.query,
                    app_count=count,
                    target_action="open",
                )
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak_default)
            return ok, msg

        if parsed.intent == IntentType.SPLIT_WINDOWS and parsed.query:
            side, _, app_part = parsed.query.partition(":")
            target_app = app_part or self.context.get_snapshot().get("active_app") or ""
            tracked = self._recent_window_ids.get(target_app.lower(), ())
            ok, msg = self.system.split_windows_half(side, target_app, window_ids=tracked)
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak_default)
            return ok, msg

        if parsed.intent == IntentType.RUN_IN_TERMINAL and parsed.query:
            cmd_text = parsed.query.strip()
            if re.search(r"\b(?:enroll[_ -]voice|owner_voiceprint)\b", cmd_text, re.IGNORECASE):
                msg = "Start owner voice enrollment yourself from a terminal."
                self._notify(msg, CircleState.IDLE, speak=speak_default, local_only=True)
                return False, msg
            inst_idx = parsed.value if parsed.value is not None else 0
            risky_cmd = bool(
                re.search(
                    r"\b(?:rm(?:\s+-[a-z]*|\s+rf?)?|mkfs(?:\.\w+)?|dd\b|shutdown|reboot|poweroff|sudo|killall|pkill|chmod\s+777)\b",
                    f"{cmd_text} {raw_text}",
                    re.IGNORECASE,
                )
            )
            if risky_cmd:
                msg = self._arm_confirmation(
                    f"Confirm running '{cmd_text}' in terminal?",
                    lambda: self._execute_terminal_cli(cmd_text, inst_idx),
                    speak=speak_default,
                    arm_voice=arm_voice_confirm,
                )
                return True, msg
            ok, msg = self._execute_terminal_cli(cmd_text, inst_idx)
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak_default)
            return ok, msg

        if parsed.intent == IntentType.WINDOW_ACTION and parsed.query:
            action, _, app_part = parsed.query.partition(":")
            return self._handle_window_action(action, app_part, raw_text, speak_default, arm_voice_confirm)

        if parsed.intent == IntentType.BRIGHTNESS_SET and parsed.value is not None:
            ok, msg = self.system.set_brightness_percent(parsed.value)
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak_default)
            return ok, msg

        if parsed.intent == IntentType.BRIGHTNESS_UP:
            ok, msg = self.system.adjust_brightness(parsed.value or 10)
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak_default)
            return ok, msg

        if parsed.intent == IntentType.BRIGHTNESS_DOWN:
            ok, msg = self.system.adjust_brightness(-(parsed.value or 10))
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak_default)
            return ok, msg

        if parsed.intent == IntentType.NIGHT_LIGHT_TOGGLE:
            mode = parsed.query or "toggle"
            enable = True if mode == "on" else (False if mode == "off" else None)
            ok, msg = self.system.toggle_night_light(enable=enable)
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak_default)
            return ok, msg

        if parsed.intent == IntentType.SYSTEM_VOLUME:
            ok, msg = self.system.system_volume(parsed.query or "status", parsed.value)
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak_default)
            return ok, msg

        if parsed.intent == IntentType.MICROPHONE:
            ok, msg = self.system.microphone_mute(parsed.query or "status")
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak_default)
            return ok, msg

        if parsed.intent in (IntentType.WIFI_CONNECT, IntentType.BLUETOOTH_CONNECT):
            radio = "wifi" if parsed.intent == IntentType.WIFI_CONNECT else "bluetooth"
            target, msg = self.system.find_saved_network(radio, parsed.query or "")
            if target is None:
                self._notify(msg, CircleState.IDLE, speak=speak_default)
                return False, msg

            label = "Wi-Fi profile" if radio == "wifi" else "Bluetooth device"
            name = target.name if not target.ssid or target.ssid == target.name else f"{target.name} ({target.ssid})"
            prompt = self._arm_confirmation(
                f"Confirm connecting to {label} {name}?",
                lambda: self.system.connect_saved_network(target),
                speak=speak_default,
                arm_voice=arm_voice_confirm,
                local_only=True,
            )
            return True, prompt

        if parsed.intent in (IntentType.RADIO_STATUS, IntentType.RADIO_CONTROL):
            radio = parsed.query or ""
            current, msg = self.system.radio_power(radio)
            if current is not None and parsed.intent == IntentType.RADIO_CONTROL:
                enable = not current if parsed.value is None else bool(parsed.value)
                if enable != current:
                    label = "Wi-Fi" if radio == "wifi" else "Bluetooth"
                    mode = "on" if enable else "off"
                    prompt = self._arm_confirmation(
                        f"Confirm turning {label} {mode}?",
                        lambda: self.system.set_radio_power(radio, enable),
                        speak=speak_default,
                        arm_voice=arm_voice_confirm,
                    )
                    return True, prompt

            ok = current is not None
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak_default)
            return ok, msg

        if parsed.intent == IntentType.BATTERY_STATUS:
            ok, msg = self.system.get_battery_status()
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak_default)
            return ok, msg

        if parsed.intent == IntentType.SYSTEM_STATUS:
            msg = format_system_status_summary()
            self._notify(msg, CircleState.RESPONDING, speak=speak_default)
            return True, msg

        if parsed.intent == IntentType.SYSTEM_TIME:
            msg = self.system.get_time_summary()
            self._notify(msg, CircleState.RESPONDING, speak=speak_default)
            return True, msg

        if parsed.intent == IntentType.LOCK_SCREEN:
            ok, msg = self.system.lock_screen()
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak_default)
            return ok, msg

        if parsed.intent == IntentType.SCREENSHOT:
            ok, msg = self.system.take_screenshot()
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak_default)
            return ok, msg

        if parsed.intent == IntentType.TIMER_SET and parsed.value:
            ok, msg, _ = self.timers.set_timer(parsed.value, label=parsed.query)
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak_default)
            return ok, msg

        if parsed.intent == IntentType.TIMER_STATUS:
            ok, msg = self.timers.get_status()
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak_default)
            return ok, msg

        if parsed.intent == IntentType.TIMER_CANCEL:
            ok, msg = self.timers.cancel_all()
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak_default)
            return ok, msg

        if parsed.intent in (IntentType.REMINDER_SET, IntentType.REMINDER_LIST, IntentType.REMINDER_CANCEL):
            if parsed.intent == IntentType.REMINDER_SET:
                ok, msg = self.reminders.schedule(parsed.query or "", on_added=self.context.remember_reminder)
            elif parsed.intent == IntentType.REMINDER_LIST:
                ok, msg = self.reminders.list_pending()
            else:
                return self._handle_reminder_cancel(parsed.query or "", speak_default, arm_voice_confirm)
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak_default, local_only=True)
            return ok, msg

        if parsed.intent == IntentType.SCROLL:
            direction = parsed.query or "down"
            ok = self.desktop.scroll(direction, steps=parsed.value or 5)
            msg = f"Scrolled {direction}." if ok else f"Could not scroll {direction}."
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=False)
            return ok, msg

        if parsed.intent in (IntentType.CLIPBOARD_READ, IntentType.CLIPBOARD_SEARCH):
            if arm_voice_confirm and self.lockscreen_monitor and self.lockscreen_monitor.is_locked:
                msg = "Unlock the screen to use the clipboard by voice."
                self._notify(msg, CircleState.IDLE, speak=speak_default)
                return False, msg

            ok, text = self.desktop.read_clipboard_text()
            if not ok:
                self._notify(text, CircleState.IDLE, speak=speak_default and arm_voice_confirm)
                return False, text

            if parsed.intent == IntentType.CLIPBOARD_SEARCH:
                ok, result = self.web_search.answer_clipboard_query(text)
                display = "Clipboard lookup finished." if ok else "Clipboard lookup unavailable."
            else:
                result = format_clipboard_readout(text)
                display = "Clipboard text ready."

            if speak_default and arm_voice_confirm and self.enable_tts:
                self.voice_engine.mute_for(1.2)
                if not self.tts.speak(result, non_blocking=True, local_only=True):
                    self._notify("Local speech is unavailable.", CircleState.IDLE, speak=False)
                    return False, "Local speech is unavailable."
            self._notify(display, CircleState.RESPONDING if ok else CircleState.IDLE, speak=False)
            return ok, result

        if parsed.intent == IntentType.OPEN_IN_CHROME:
            self.context.clear_screen_target()
            ok, msg = self.system.open_in_chrome(parsed.query or "")
            if ok:
                self.context.record_turn(
                    raw_text, parsed.intent.name, app="chrome", target_action="open_site", query=parsed.query,
                )
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak_default)
            return ok, msg

        if parsed.intent == IntentType.POWER_PROFILE and parsed.query:
            ok, msg = self.system.set_power_profile(parsed.query)
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak_default)
            return ok, msg

        if parsed.intent == IntentType.UNSUPPORTED_HARDWARE:
            kind = parsed.query or "hardware"
            if kind == "fan":
                msg = (
                    "Direct fan speed control isn't supported on this hardware, "
                    "though I can switch power profiles to performance, balanced, or power saver."
                )
            elif kind == "wifi":
                msg = "I can check Wi-Fi radio status or turn it on or off."
            else:
                msg = "I can check Bluetooth adapter status or turn it on or off."
            self._notify(msg, CircleState.IDLE, speak=speak_default)
            return False, msg

        if parsed.intent == IntentType.STOP_LISTENING:
            self.is_dictating = False
            self.set_wake_word_enabled(False)
            msg = "Wake word paused. Use the tray icon or alexa turn on to resume."
            self._notify(msg, CircleState.IDLE, speak=speak_default)
            return True, msg

        if parsed.intent == IntentType.START_LISTENING:
            self.set_wake_word_enabled(True)
            msg = "Wake word listening enabled."
            self._notify(msg, CircleState.RESPONDING, speak=speak_default)
            return True, msg

        if parsed.intent in (IntentType.SPEAKER_LOCK_ON, IntentType.SPEAKER_LOCK_OFF):
            enabled = parsed.intent == IntentType.SPEAKER_LOCK_ON
            ok, msg = self._change_speaker_lock(enabled)
            self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak_default, local_only=True)
            return ok, msg

        return None

    def _change_speaker_lock(self, enabled: bool) -> Tuple[bool, str]:
        with self._speaker_setting_lock:
            if enabled:
                try:
                    self.voice_engine.prepare_speaker_lock()
                except SpeakerVerificationError as exc:
                    return False, str(exc)
            self.memory.set_fact("speaker lock", "on" if enabled else "off")
            self.voice_engine.set_speaker_lock(enabled)
        return True, "I’ll only respond to the enrolled owner." if enabled else "I can listen to other voices again."

    def _start_notes(self) -> Tuple[bool, str]:
        with self._notes_lock:
            if self._notes_session is not None:
                return False, "A live notes session is already active."
            if not self.voice_engine.can_transcribe:
                message = "The offline transcriber is unavailable."
                self._notify(message, CircleState.IDLE)
                return False, message
            try:
                session = LiveNotesSession(
                    window_lister=self.screen_locator._window_lister,
                    paste=lambda text, focused: self._notes_clipboard.paste(text, focused, self.desktop.paste_at_end),
                    can_preview=lambda: not (self.lockscreen_monitor and self.lockscreen_monitor.is_locked),
                )
            except OSError:
                message = "I couldn't create a private notes file."
                self._notify(message, CircleState.IDLE)
                return False, message
            self._notes_session = session
            if not self.voice_engine.set_notes_mode(True):
                session.stop()
                self._notes_session = None
                message = "The offline transcriber is unavailable."
                self._notify(message, CircleState.IDLE)
                return False, message
            self.is_dictating = False
            message = "Taking live discussion notes in Notepad." if session.has_editor else "Taking live discussion notes to a private file."
            self._update_interaction(CircleState.LISTENING, message)
            return True, message

    def on_notes_chunk_captured(self, text: str) -> None:
        """Accept discussion text without passing it through the command router."""
        if note_command(text) == "stop":
            self._stop_notes(speak=True)
            return
        with self._notes_lock:
            session = self._notes_session
        if session is not None:
            try:
                lines = session.append_transcript(text)
            except OSError:
                logger.error("Could not persist a live notes chunk")
                self._update_interaction(CircleState.LISTENING, "Notes storage failed. Earlier notes are in the recovery file.")
                return
            if lines and not self._notes_finishing:
                self._update_interaction(CircleState.LISTENING, "Taking live discussion notes.")

    def _stop_notes(self, speak: bool) -> Tuple[bool, str]:
        with self._notes_lock:
            session = self._notes_session
            if self._notes_finishing:
                return True, "Finishing the recorded audio."
            if session is None:
                return False, "No live notes session is active."
            self._notes_finishing = True
        try:
            self.voice_engine.set_notes_mode(False)
            path, stats = session.stop()
        except OSError:
            message = f"Couldn't finish saving. The recovery copy is at {session.shadow_path}."
            self._notify(message, CircleState.IDLE, speak=False)
            return False, message
        finally:
            with self._notes_lock:
                self._notes_session = None
                self._notes_finishing = False
        summary = f"Saved {stats.pointers} pointers and {stats.actions} action items to your notes."
        self._notify(summary, CircleState.RESPONDING, speak=speak, local_only=True)
        return True, f"{summary} {path}"

    def _update_interaction(self, state: CircleState, message: str = "", duration: float = 0) -> None:
        with self._interaction_lock:
            if self._idle_timer is not None:
                self._idle_timer.cancel()
                self._idle_timer = None
            self.ipc.broadcast(state.name, message)
            if self.widget:
                if duration or (self._notes_session is not None and state == CircleState.LISTENING and message):
                    self.widget.show_status(message, state=state, duration_sec=duration)
                else:
                    self.widget.update_state(state)
            if self.tray:
                self.tray.update_state(state)
            if duration:
                timer = threading.Timer(duration, self._expire_interaction)
                timer.daemon = True
                self._idle_timer = timer
                timer.start()

    def _expire_interaction(self) -> None:
        with self._interaction_lock:
            if threading.current_thread() is not self._idle_timer:
                return
            self._finish_interaction_locked()

    def _on_speech_finished(self) -> None:
        with self._interaction_lock:
            if self._idle_timer is None:
                return
            self._idle_timer.cancel()
            self._finish_interaction_locked()

    def _finish_interaction_locked(self) -> None:
        self._idle_timer = None
        state = CircleState.LISTENING if self._notes_session is not None and not self._notes_finishing else CircleState.IDLE
        self.ipc.broadcast(state.name, "Taking live discussion notes." if state == CircleState.LISTENING else "")
        if self.widget and state == CircleState.LISTENING:
            self.widget.update_state(state)
        elif self.widget and state == CircleState.IDLE:
            self.widget.update_state(state)
        if self.tray:
            self.tray.update_state(state)
        try:
            if not (self.spotify.is_running() and self.spotify.get_playback_status() == "Playing"):
                self._mute_quickshell_audio(False)
        except Exception:
            pass

    def _is_screen_locked(self) -> bool:
        return bool(self.lockscreen_monitor and self.lockscreen_monitor.is_locked)

    def _handle_meet_or_paste(self, parsed: ParsedIntent, speak: bool, arm_voice: bool) -> Tuple[bool, str]:
        sequence = getattr(self._chain_context, "meet", None)
        if self._is_screen_locked():
            ok, msg = False, "Unlock the screen to paste from the clipboard or control Google Meet."
        elif parsed.intent == IntentType.PASTE_COPIED:
            if sequence is not None or parsed.query == "meet":
                ok, msg = self.meet.paste_code(sequence)
            else:
                readable, _ = self.desktop.read_clipboard_text()
                ok = readable and not self._is_screen_locked() and self.desktop.paste()
                msg = "Pasted the clipboard into the focused field." if ok else "I couldn't paste the clipboard."
        elif parsed.query in ("join", "join_reference"):
            lobby = self.meet.get_lobby(sequence)
            if lobby is None:
                ok, msg = False, "Open the Google Meet lobby in the active Chrome tab first."
            elif parsed.query == "join" and sequence is not None and sequence.both_off:
                ok, msg = self.meet.join(lobby)
            else:
                media = self.meet.media_states(lobby)
                if media is None:
                    ok, msg = False, "I couldn't verify the microphone and camera in the Google Meet lobby."
                else:
                    mic = "on" if media[0] else "off"
                    camera = "on" if media[1] else "off"
                    return True, self._arm_confirmation(
                        format_readback(f"join the current Google Meet with your mic {mic} and camera {camera}"),
                        lambda: self.meet.join(lobby, expected_media=media), speak, arm_voice, local_only=True,
                    )
        else:
            ok, msg = self.meet.turn_off(parsed.query or "both_off", sequence)
        self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak, local_only=True)
        return ok, msg

    def _handle_read_screen(self, query: str, mode: str, speak: bool, arm_voice: bool) -> Tuple[bool, str]:
        self.context.clear_screen_target()
        if self._is_screen_locked():
            ok, msg = False, "Unlock the screen first to use screen vision."
        elif mode == "pointer":
            position_only = self.parser.normalize(query).startswith("where is ")
            ok, msg = self.screen_reader.inspect_under_pointer(position_only=position_only)
        elif mode == "motion":
            ok, msg = self.screen_reader.describe_pointer_motion()
        elif mode == "history":
            ok, msg = self.screen_reader.describe_history()
        elif mode == "recognize" and self.parser.normalize(query) == "open google lens":
            ok, msg = self.system.open_in_chrome("https://lens.google.com/")
        else:
            snapshot = self.screen_reader.capture_snapshot() if mode == "generic" else None
            if snapshot and len(snapshot.visible_lines) >= 12:
                prompt = (
                    f"You're in {snapshot.app_name} ({snapshot.window_title}) with {len(snapshot.visible_lines)} lines of text. "
                    "Want a quick summary, everything read out, or something specific like errors or links?"
                )
                return True, self._arm_clarification(
                    "screen_read", prompt, "", speak, arm_voice, screen_snapshot=snapshot,
                )
            ok, msg = self.screen_reader.answer_question(
                query, web_search=self.web_search, mode=mode, snapshot=snapshot,
            )
        self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak, local_only=True)
        return ok, msg

    def _handle_check_link_safety(self, query: str, speak: bool, inspect_redirects: bool = False) -> Tuple[bool, str]:
        self.context.clear_screen_target()
        q_low = (query or "").casefold()
        direct = extract_first_url(query)
        if self._is_screen_locked() and not direct:
            ok, msg = False, "Unlock the screen first to inspect a screen or clipboard link."
        elif not direct and re.search(r"\b(?:copied|clipboard)\b", q_low):
            ok, clip_text = self.desktop.read_clipboard_text()
            if ok:
                found = extract_first_url(clip_text)
                target = found or clip_text
                if found or context_web_url(target):
                    self.context.remember_screen_link(target)
                msg = assess_url_safety(target).summary()
                if inspect_redirects:
                    msg = f"{msg} {peek_url_redirects(target)}"
            else:
                msg = clip_text
        else:
            named_context = bool(re.search(r"\b(?:that|it)\b", q_low)) and "on my screen" not in q_low
            target = self.context.recent_screen_link(qr_only="qr" in q_low) if named_context else None
            if inspect_redirects or target:
                ok, msg = self.screen_reader.check_link_safety(query, inspect_redirects=inspect_redirects, context_target=target)
            else:
                ok, msg = self.screen_reader.check_link_safety(query)
        self._notify(msg, CircleState.RESPONDING if ok else CircleState.IDLE, speak=speak, local_only=True)
        return ok, msg

    def _handle_open_context_link(self, query: str, speak: bool, arm_voice: bool) -> Tuple[bool, str]:
        self.context.clear_screen_target()
        if self._is_screen_locked():
            return False, "Unlock the screen first to open a screen or QR link."

        target, recheck = self._context_link_target(query)
        if not target:
            msg = "I couldn't find a link or QR code to open."
            self._notify(msg, CircleState.IDLE, speak=speak, local_only=True)
            return False, msg

        report = assess_url_safety(target)
        url = context_web_url(target)
        if url is None:
            msg = f"{report.summary()} Opening in Chrome requires a valid HTTP or HTTPS address."
            self._notify(msg, CircleState.IDLE, speak=speak, local_only=True)
            return False, msg

        def open_link() -> Tuple[bool, str]:
            if self._is_screen_locked():
                return False, "Unlock the screen first to open the link."
            if recheck() != target:
                return False, "That link changed or is no longer available. Ask me to find it again."
            ok, message = self.system.open_in_chrome(url)
            if ok:
                self.context.record_turn(query, IntentType.OPEN_IN_CHROME.name, app="chrome", target_action="open_site", query=url)
            return ok, message

        domain = urlsplit(url).hostname
        action = f"open the {domain} link in Chrome"
        if report.verdict == "unsafe":
            msg = (
                f"Blocked {domain}. {report.summary()} "
                f"{format_readback(f'override the warning and {action}')} Say or type ‘open unsafe link’ to override."
            )
            return False, self._arm_confirmation(
                msg, open_link, speak, arm_voice, local_only=True, affirmative="open unsafe link",
            )
        if report.verdict == "caution":
            reason = ". ".join(report.reasons) + "."
        else:
            reason = ""
        return True, self._arm_confirmation(
            format_readback(action, reason), open_link, speak, arm_voice, local_only=True,
        )

    def _context_link_target(self, query: str) -> Tuple[Optional[str], Callable[[], Optional[str]]]:
        if self.context.is_chrome_reference(query):
            def history_site():
                site = self.context.recent_chrome_site()
                return chrome_url(site) if site else None

            return history_site(), history_site

        previous = "before that" in query or "previous link" in query
        source = "screen" if "link on " in query else "qr" if re.search(r"\bqr\b", query) else "either"

        def cached():
            return self.context.recent_screen_link(qr_only=source == "qr", previous=previous)

        if source != "screen":
            target = cached()
            if target or previous:
                return target, cached

        def visible():
            return self.screen_reader.find_link(source=source)[0]

        return visible(), visible

    def _on_telemetry_alert(self, message: str) -> None:
        """Emit background telemetry alerts only while wake-word listening is active."""
        wake_attr = getattr(self.voice_engine, "is_wake_word_enabled", True)
        wake_enabled = wake_attr() if callable(wake_attr) else bool(wake_attr)
        if not wake_enabled:
            logger.debug("Suppressing telemetry alert while wake word is disabled: %s", message)
            return
        self._notify(message, CircleState.RESPONDING, speak=True)

    def _notify(
        self, message: str, state: CircleState, speak: bool = True, *,
        local_only: bool = False, duration: float = 4.0,
    ) -> None:
        """Display transient feedback and optionally speak it."""
        logger.info("Notification: %s", message)
        will_speak = speak and self.enable_tts and self._notes_session is None
        caption_duration = max(duration, 30.0) if (will_speak and isinstance(self.tts, TTSFeedback)) else duration
        self._update_interaction(state, message, duration=caption_duration)

        if will_speak:
            self.voice_engine.mute_for(1.2)
            if local_only:
                self.tts.speak(message, non_blocking=True, local_only=True)
            else:
                self.tts.speak(message, non_blocking=True)

    def start(self) -> None:
        """Start voice engine background listening."""
        logger.info("Starting Mini Alexa background listening...")
        self.ipc.start()
        self.spotify.start_playback_watcher()
        self.telemetry.start()
        self.screen_context_monitor.start()
        self.voice_engine.start_listening()
        self.reminders.start()
        if self.link is not None:
            self.link.service.start()

    def stop(self) -> None:
        """Stop voice engine listening cleanly."""
        logger.info("Stopping Mini Alexa daemon...")
        self.voice_engine.stop_listening()
        if self._notes_session is not None:
            self._stop_notes(speak=False)
        self.ipc.stop()
        if self.link is not None:
            self.voice_engine.on_wake_claim = None
            self.link.service.stop()
            self.link = None
        self.reminders.stop()
        self.timers.stop()
        self.telemetry.stop()
        self.screen_context_monitor.stop()
        self.memory.close()
        with self._confirmation_lock:
            self._pending_confirmation = None
        self._pending_clarification = None
        with self._interaction_lock:
            if self._idle_timer is not None:
                self._idle_timer.cancel()
                self._idle_timer = None
        self.spotify.stop_playback_watcher()
        try:
            self.desktop.close()
        except Exception:
            pass


def main() -> None:
    """CLI entry point for running the Mini Alexa daemon."""
    import os
    parser = argparse.ArgumentParser(description="Mini Alexa Lockscreen Daemon")
    parser.add_argument("--headless", action="store_true", help="Run without graphical overlay widget")
    parser.add_argument("--no-tts", action="store_true", help="Disable spoken voice feedback")
    parser.add_argument("--debug", action="store_true", help="Enable verbose debug logging")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    # urllib3 request traces contain search query parameters.
    logging.getLogger("urllib3.connectionpool").setLevel(logging.WARNING)

    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)

    widget = None
    tray = None
    monitor = LockscreenMonitor()
    pointer_overlay = None
    if not args.headless:
        widget = AlexaLockscreenWidget(auto_hide_idle=not monitor.is_locked)
        pointer_overlay = ScreenPointerOverlay()

        pointer_overlay.point_requested.connect(widget.start_pointer)
        pointer_overlay.animation_finished.connect(widget.finish_pointer)

        icon_path = os.path.join(_PROJECT_ROOT, "assets", "alexa.png")
        tray = MiniAlexaTrayIcon(
            icon_path=icon_path,
            on_toggle_overlay=lambda: widget.show() if widget.isHidden() else widget.hide(),
            on_quit=QApplication.quit,
        )
        tray.show()

    daemon = MiniAlexaDaemon(
        widget=widget,
        tray_icon=tray,
        lockscreen_monitor=monitor,
        pointer_overlay=pointer_overlay,
        enable_tts=not args.no_tts,
    )
    if tray:
        tray.set_wake_word(daemon.wake_word)
        tray._on_toggle_wake_word = daemon.set_wake_word_enabled
        tray._on_open_spotify = lambda: daemon.spotify.ensure_running()

    daemon.start()

    # Handle system termination signals gracefully
    def _sig_handler(signum, frame):
        logger.info("Received termination signal %s, shutting down...", signum)
        daemon.stop()
        QApplication.quit()

    signal.signal(signal.SIGINT, _sig_handler)
    signal.signal(signal.SIGTERM, _sig_handler)

    # Periodic timer to allow Python signal handlers to run within the Qt event loop
    timer = QApplication.instance()
    sig_timer = None
    if timer:
        from PyQt6.QtCore import QTimer

        sig_timer = QTimer()
        sig_timer.timeout.connect(lambda: None)
        sig_timer.start(500)

    try:
        sys.exit(app.exec())
    finally:
        daemon.stop()


if __name__ == "__main__":
    main()
