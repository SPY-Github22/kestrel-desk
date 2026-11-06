"""Acoustic Voice Engine and TTS Feedback for Mini Alexa Lockscreen.

Handles offline wake-word detection ("Alexa"), command transcription (Vosk),
and acoustic spoken responses (espeak-ng), strictly without using any LLMs.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import shutil
import subprocess
import threading
import time
from enum import Enum, auto
from typing import Callable, List, Optional

logger = logging.getLogger(__name__)

DEFAULT_MODEL_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "models",
    "vosk-model-small-en-us-0.15",
)


class VoiceState(Enum):
    """Internal states of the acoustic listening pipeline."""

    IDLE = auto()
    LISTENING_FOR_WAKE_WORD = auto()
    RECORDING_COMMAND = auto()


class TTSFeedback:
    """Spoken voice feedback using local, offline speech synthesis (espeak-ng)."""

    def __init__(
        self,
        voice: str = "en-us",
        speed: int = 160,
        pitch: int = 55,
        tts_binary: Optional[str] = None,
    ) -> None:
        """Initialize TTS synthesizer settings."""
        self.voice = voice
        self.speed = speed
        self.pitch = pitch
        if tts_binary and os.path.exists(tts_binary):
            self._binary = tts_binary
        elif tts_binary:
            self._binary = shutil.which(tts_binary)
        else:
            self._binary = shutil.which("espeak-ng") or shutil.which("espeak")
        self._current_process: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        self._is_speaking = False

    def is_speaking(self) -> bool:
        """Check if speech synthesis audio is currently actively playing."""
        with self._lock:
            return self._is_speaking

    def speak(self, text: str, non_blocking: bool = True) -> bool:
        """Synthesize and speak text aloud locally."""
        if not text.strip():
            return False

        if not self._binary:
            logger.warning("No TTS binary (espeak-ng/espeak) found on system.")
            return False

        cmd = [
            self._binary,
            "-v",
            self.voice,
            "-s",
            str(self.speed),
            "-p",
            str(self.pitch),
            text,
        ]

        def _run_synthesis() -> None:
            with self._lock:
                self._is_speaking = True
                if self._current_process and self._current_process.poll() is None:
                    try:
                        self._current_process.terminate()
                    except Exception:
                        pass
                try:
                    self._current_process = subprocess.Popen(
                        cmd,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                except Exception as exc:
                    logger.error("TTS synthesis error: %s", exc)
                    self._is_speaking = False
                    return

            try:
                self._current_process.wait()
            except Exception as exc:
                logger.error("TTS wait error: %s", exc)
            finally:
                # Small echo-dissipation pause to ensure microphone doesn't capture tail
                time.sleep(0.4)
                with self._lock:
                    self._is_speaking = False

        if non_blocking:
            thread = threading.Thread(target=_run_synthesis, daemon=True)
            thread.start()
            return True
        else:
            _run_synthesis()
            return True


class VoiceEngine:
    """Acoustic voice detector and command transcriber powered by Vosk."""

    def __init__(
        self,
        model_path: str = DEFAULT_MODEL_PATH,
        sample_rate: int = 16000,
        wake_phrases: Optional[List[str]] = None,
        command_timeout: float = 4.0,
        silence_timeout: float = 1.2,
        tts_feedback: Optional[TTSFeedback] = None,
        on_wake_detected: Optional[Callable[[], None]] = None,
        on_command_captured: Optional[Callable[[str], None]] = None,
        on_listening_timeout: Optional[Callable[[], None]] = None,
    ) -> None:
        """Initialize Vosk recognizers and audio processing state."""
        self.sample_rate = sample_rate
        self.model_path = model_path
        self.wake_phrases = wake_phrases or ["alexa", "hey alexa"]
        self.command_timeout = command_timeout
        self.silence_timeout = silence_timeout
        self.tts = tts_feedback

        self.on_wake_detected = on_wake_detected
        self.on_command_captured = on_command_captured
        self.on_listening_timeout = on_listening_timeout

        self.state = VoiceState.LISTENING_FOR_WAKE_WORD
        self._command_start_time: float = 0.0
        self._last_speech_time: float = 0.0
        self._mute_until: float = 0.0
        self._is_running = False
        self._audio_stream = None
        self._audio_queue: queue.Queue[bytes] = queue.Queue()
        self._worker_thread: Optional[threading.Thread] = None

        self._model = None
        self._wake_recognizer = None
        self._command_recognizer = None
        self._init_models()

    def mute_for(self, duration_sec: float) -> None:
        """Temporarily mute incoming microphone processing for duration_sec."""
        self._mute_until = max(self._mute_until, time.monotonic() + duration_sec)
        if self._wake_recognizer:
            self._wake_recognizer.Reset()

    def _init_models(self) -> None:
        """Load the offline Vosk acoustic model and create recognizers."""
        if not os.path.exists(self.model_path):
            logger.warning("Vosk acoustic model directory not found at: %s", self.model_path)
            return

        import vosk

        vosk.SetLogLevel(-1)  # suppress verbose C++ debug logs
        self._model = vosk.Model(self.model_path)

        # Grammar-restricted recognizer for ultra-low CPU wake word spotting
        grammar_list = list(self.wake_phrases) + ["[unk]"]
        self._wake_recognizer = vosk.KaldiRecognizer(
            self._model,
            float(self.sample_rate),
            json.dumps(grammar_list),
        )

        # Open-vocabulary recognizer for speech-to-text command transcription
        self._command_recognizer = vosk.KaldiRecognizer(
            self._model,
            float(self.sample_rate),
        )

    def process_audio_chunk(self, chunk: bytes) -> Optional[str]:
        """Process a single PCM 16kHz 16-bit mono audio chunk.

        Returns recognized command string when a command cycle completes, else None.
        """
        now = time.monotonic()

        # Suppress processing while TTS is speaking or during acoustic cooldown
        if now < self._mute_until or (self.tts and self.tts.is_speaking()):
            if self._wake_recognizer:
                self._wake_recognizer.Reset()
            return None

        # ---------------------------------------------------------------------
        # Phase 1: Listening for Wake Word ("Alexa")
        # ---------------------------------------------------------------------
        if self.state == VoiceState.LISTENING_FOR_WAKE_WORD:
            if not self._wake_recognizer:
                return None

            if self._wake_recognizer.AcceptWaveform(chunk):
                res = json.loads(self._wake_recognizer.Result())
                text = res.get("text", "").lower()
                for phrase in self.wake_phrases:
                    if phrase in text:
                        logger.info("Wake word detected: '%s'", phrase)
                        self.state = VoiceState.RECORDING_COMMAND
                        self._command_start_time = now
                        self._last_speech_time = now
                        self._command_recognizer.Reset()
                        if self.on_wake_detected:
                            self.on_wake_detected()
                        return None
            else:
                partial = json.loads(self._wake_recognizer.PartialResult())
                p_text = partial.get("partial", "").lower()
                for phrase in self.wake_phrases:
                    if phrase in p_text:
                        logger.info("Wake word detected in partial stream: '%s'", phrase)
                        self.state = VoiceState.RECORDING_COMMAND
                        self._command_start_time = now
                        self._last_speech_time = now
                        self._wake_recognizer.Reset()
                        self._command_recognizer.Reset()
                        if self.on_wake_detected:
                            self.on_wake_detected()
                        return None

            return None

        # ---------------------------------------------------------------------
        # Phase 2: Recording and Transcribing Command
        # ---------------------------------------------------------------------
        if self.state == VoiceState.RECORDING_COMMAND:
            if not self._command_recognizer:
                self.state = VoiceState.LISTENING_FOR_WAKE_WORD
                return None

            # Check overall command timeout
            if (now - self._command_start_time) > self.command_timeout:
                logger.info("Command recording timed out after %.1fs", self.command_timeout)
                final_res = json.loads(self._command_recognizer.FinalResult())
                cmd_text = final_res.get("text", "").strip()
                self._finish_command(cmd_text)
                return cmd_text if cmd_text else None

            # Feed chunk to open-vocabulary recognizer
            if self._command_recognizer.AcceptWaveform(chunk):
                res = json.loads(self._command_recognizer.Result())
                cmd_text = res.get("text", "").strip()
                if cmd_text:
                    self._finish_command(cmd_text)
                    return cmd_text
            else:
                partial = json.loads(self._command_recognizer.PartialResult())
                partial_text = partial.get("partial", "").strip()
                if partial_text:
                    self._last_speech_time = now
                elif (now - self._last_speech_time) > self.silence_timeout and (
                    now - self._command_start_time
                ) > 1.5:
                    # Trailing silence after speech detected -> end command capture early
                    final_res = json.loads(self._command_recognizer.FinalResult())
                    cmd_text = final_res.get("text", "").strip()
                    self._finish_command(cmd_text)
                    return cmd_text if cmd_text else None

            return None

        return None

    def _finish_command(self, cmd_text: str) -> None:
        """Reset state back to wake-word detection and trigger callback."""
        self.state = VoiceState.LISTENING_FOR_WAKE_WORD
        if self._wake_recognizer:
            self._wake_recognizer.Reset()

        if cmd_text:
            logger.info("Command captured: '%s'", cmd_text)
            if self.on_command_captured:
                self.on_command_captured(cmd_text)
        else:
            logger.info("No speech detected during command window.")
            if self.on_listening_timeout:
                self.on_listening_timeout()

    def start_listening(self) -> None:
        """Start background microphone capture thread using sounddevice."""
        if self._is_running:
            return

        import sounddevice as sd

        self._is_running = True

        def _audio_callback(indata, frames, time_info, status):
            if status:
                logger.debug("Audio callback status: %s", status)
            self._audio_queue.put(bytes(indata))

        self._audio_stream = sd.RawInputStream(
            samplerate=self.sample_rate,
            blocksize=4000,  # 0.25 second chunks at 16kHz
            dtype="int16",
            channels=1,
            callback=_audio_callback,
        )
        self._audio_stream.start()

        def _worker():
            while self._is_running:
                try:
                    chunk = self._audio_queue.get(timeout=0.2)
                    self.process_audio_chunk(chunk)
                except queue.Empty:
                    continue
                except Exception as exc:
                    logger.error("Error in audio worker thread: %s", exc)

        self._worker_thread = threading.Thread(target=_worker, daemon=True)
        self._worker_thread.start()
        logger.info("VoiceEngine live microphone stream started.")

    def stop_listening(self) -> None:
        """Stop background audio capture thread and close microphone stream."""
        self._is_running = False
        if self._audio_stream:
            try:
                self._audio_stream.stop()
                self._audio_stream.close()
            except Exception as exc:
                logger.debug("Error closing audio stream: %s", exc)
            self._audio_stream = None

        if self._worker_thread and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=1.0)
        logger.info("VoiceEngine microphone stream stopped.")
