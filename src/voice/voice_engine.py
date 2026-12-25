"""Acoustic Voice Engine and TTS Feedback for Mini Alexa Lockscreen.

Handles low-CPU wake-word detection ("Alexa" via Vosk) and high-accuracy
multilingual acoustic speech-to-text (Whisper tiny) supporting all languages (Hindi, English, etc.)
strictly without using any LLMs.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from enum import Enum, auto
from typing import Any, Callable, List, Optional

import numpy as np

from src.voice.notes_capture import NotesCapture
from src.voice.speaker_verifier import SpeakerVerifier

logger = logging.getLogger(__name__)

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_MODEL_PATH = os.path.join(
    _REPO_ROOT,
    "models",
    "vosk-model-small-en-us-0.15",
)


class VoiceState(Enum):
    """Internal states of the acoustic listening pipeline."""

    IDLE = auto()
    LISTENING_FOR_WAKE_WORD = auto()
    RECORDING_COMMAND = auto()
    MEETING_NOTES = auto()


class TTSFeedback:
    """Spoken voice feedback supporting high-definition Microsoft Edge Neural Voices
    with local disk audio caching, zero-latency playback via mpv, and seamless offline
    fallback to espeak-ng.
    """

    PRONUNCIATION_OVERRIDES = {
        r"\b[Pp]ragnay\b": "Prag-nay",
        r"\b[Pp]ranay\b": "Prah-nay",
    }

    @classmethod
    def format_spoken_text(cls, text: str) -> str:
        """Apply phonetic overrides for names and words that TTS models mispronounce."""
        import re

        spoken = text
        for pattern, replacement in cls.PRONUNCIATION_OVERRIDES.items():
            spoken = re.sub(pattern, replacement, spoken)
        return spoken

    def __init__(
        self,
        voice: str = "en-us+f3",
        speed: int = 160,
        pitch: int = 55,
        tts_binary: Optional[str] = None,
        cache_dir: Optional[str] = None,
        use_neural: bool = False,
        piper_model_path: Optional[str] = None,
    ) -> None:
        """Initialize TTS synthesizer settings."""
        self.voice = voice
        self.speed = speed
        self.pitch = pitch
        self.use_neural = use_neural
        self.cache_dir = cache_dir or os.path.expanduser("~/.cache/mini-alexa/tts")
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
        except Exception:
            pass

        if piper_model_path is not None:
            self._piper_model_path: Optional[str] = piper_model_path or None
        elif self.voice == "en-us+f3":
            default_piper = os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                "models",
                "piper",
                "en_US-amy-medium.onnx",
            )
            self._piper_model_path = default_piper if os.path.isfile(default_piper) else None
        else:
            self._piper_model_path = None
        self._piper_voice: Any = None

        # Resolve espeak binary for local offline fallback
        if tts_binary and os.path.exists(tts_binary):
            self._espeak_binary = tts_binary
            if not any(tag in self.voice.lower() for tag in ["neural", "aria", "ava", "jenny"]):
                self.use_neural = False
        elif tts_binary:
            self._espeak_binary = shutil.which(tts_binary)
            if not self._espeak_binary:
                self.use_neural = False
        else:
            self._espeak_binary = shutil.which("espeak-ng") or shutil.which("espeak")

        self._player_binary = shutil.which("mpv") or shutil.which("paplay") or shutil.which("pw-play") or shutil.which("aplay")
        self._current_process: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        self._is_speaking = False
        self._speech_seq = 0
        self._on_speech_finished: Optional[Callable[[], None]] = None

    def set_on_speech_finished(self, callback: Optional[Callable[[], None]]) -> None:
        """Register a callback invoked when the active speech utterance ends."""
        with self._lock:
            self._on_speech_finished = callback

    def is_speaking(self) -> bool:
        """Check if speech synthesis audio is currently actively playing."""
        with self._lock:
            return self._is_speaking

    def _speak_neural(self, text: str) -> bool:
        """Synthesize via edge-tts with persistent disk caching and fast audio player."""
        try:
            import edge_tts
        except ImportError:
            return False

        clean_text = text.strip()
        voice = self.voice
        if re.search(r"[\u0900-\u097F]", clean_text) and not voice.startswith("hi-"):
            voice = "hi-IN-SwaraNeural"

        cache_key = hashlib.md5(f"{voice}:{clean_text}".encode("utf-8")).hexdigest()
        out_path = os.path.join(self.cache_dir, f"{cache_key}.mp3")

        # Synthesize into cache if not already present
        if not os.path.exists(out_path):
            async def _synth() -> None:
                comm = edge_tts.Communicate(clean_text, voice)
                await comm.save(out_path)

            try:
                asyncio.run(_synth())
            except Exception as exc:
                logger.debug("edge-tts synthesis failed: %s", exc)
                return False

        if not os.path.exists(out_path) or not self._player_binary:
            return False

        cmd = [self._player_binary]
        if "mpv" in self._player_binary:
            cmd.extend(["--no-video", "--really-quiet"])
        cmd.append(out_path)

        with self._lock:
            self._current_process = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        try:
            self._current_process.wait(timeout=15.0)
            return True
        except subprocess.TimeoutExpired:
            logger.warning("Neural TTS playback timed out; terminating hung player.")
            try:
                self._current_process.terminate()
            except Exception:
                pass
            return False
        except Exception as exc:
            logger.debug("Audio playback error: %s", exc)
            return False

    def _play_audio_file(self, audio_path: str, timeout: float) -> bool:
        """Play a synthesized audio file through the configured system audio player."""
        if not self._player_binary:
            if sys.platform == "win32" and audio_path.lower().endswith(".wav"):
                try:
                    import winsound

                    winsound.PlaySound(audio_path, winsound.SND_FILENAME)
                    return True
                except Exception as exc:
                    logger.debug("Windows winsound playback error: %s", exc)
            return False

        play_cmd = [self._player_binary]
        if "mpv" in self._player_binary:
            play_cmd.extend(["--no-video", "--really-quiet"])
        play_cmd.append(audio_path)

        with self._lock:
            process = subprocess.Popen(
                play_cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._current_process = process

        try:
            process.wait(timeout=timeout)
            return process.returncode == 0
        except subprocess.TimeoutExpired:
            logger.warning("TTS playback timed out; terminating hung player.")
            try:
                if process.poll() is None:
                    process.kill()
                    process.wait()
            except Exception:
                pass
            return False
        except Exception as exc:
            logger.debug("Audio playback error: %s", exc)
            return False

    def _speak_piper(self, text: str) -> bool:
        """Local offline neural speech synthesis via Piper ONNX on CPU."""
        has_player = bool(self._player_binary) or sys.platform == "win32"
        if not self._piper_model_path or not os.path.isfile(self._piper_model_path) or not has_player:
            return False

        try:
            try:
                from piper_tts import PiperVoice
            except ImportError:
                from piper import PiperVoice  # type: ignore[no-redef]
        except ImportError:
            return False

        if self._piper_voice is None:
            self._piper_voice = PiperVoice.load(self._piper_model_path, use_cuda=False)

        words_per_second = max(1, self.speed) / 60
        timeout = max(15.0, len(text.split()) / words_per_second * 2 + 5)
        fd, wav_path = tempfile.mkstemp(prefix="kestrel_piper_", suffix=".wav")
        os.close(fd)
        try:
            with wave.open(wav_path, "wb") as wf:
                self._piper_voice.synthesize_wav(text, wf)
            if not os.path.exists(wav_path) or os.path.getsize(wav_path) == 0:
                return False
            return self._play_audio_file(wav_path, timeout)
        except Exception as exc:
            logger.debug("Piper TTS error: %s", exc)
            return False
        finally:
            try:
                os.remove(wav_path)
            except OSError:
                pass

    def _speak_espeak(self, text: str) -> bool:
        """Local offline fallback speech synthesis via espeak-ng."""
        if not self._espeak_binary:
            return False

        espeak_voice = (
            self.voice
            if not any(tag in self.voice.lower() for tag in ["neural", "aria", "ava", "jenny"])
            else "en-us+f3"
        )
        words_per_second = max(1, self.speed) / 60
        timeout = max(15.0, len(text.split()) / words_per_second * 2 + 5)

        if self._player_binary:
            fd, wav_path = tempfile.mkstemp(prefix="mini_alexa_tts_", suffix=".wav")
            os.close(fd)
            try:
                synth_cmd = [
                    self._espeak_binary,
                    "-v",
                    espeak_voice,
                    "-s",
                    str(self.speed),
                    "-p",
                    str(self.pitch),
                    "-w",
                    wav_path,
                    "--stdin",
                ]
                synth = subprocess.run(
                    synth_cmd,
                    input=text.encode("utf-8"),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=timeout,
                    check=False,
                )
                if synth.returncode != 0 or not os.path.exists(wav_path) or os.path.getsize(wav_path) == 0:
                    return False
                return self._play_audio_file(wav_path, timeout)
            except Exception as exc:
                logger.debug("espeak execution error: %s", exc)
                return False
            finally:
                try:
                    os.remove(wav_path)
                except OSError:
                    pass

        cmd = [
            self._espeak_binary,
            "-v",
            espeak_voice,
            "-s",
            str(self.speed),
            "-p",
            str(self.pitch),
            "--stdin",
        ]

        with self._lock:
            process = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._current_process = process

        try:
            # Full-screen readouts can be longer than a typical spoken reply.
            process.communicate(text.encode("utf-8"), timeout=timeout)
            return process.returncode == 0
        except subprocess.TimeoutExpired:
            logger.warning("espeak playback timed out; terminating.")
            try:
                process.kill()
                process.wait()
            except Exception:
                pass
            return False
        except Exception as exc:
            logger.debug("espeak execution error: %s", exc)
            return False

    def speak(self, text: str, non_blocking: bool = True, *, local_only: bool = False) -> bool:
        """Produce speech, optionally using only local espeak without neural synthesis."""
        if not text.strip():
            return False

        spoken_text = self.format_spoken_text(text)
        is_neural = not local_only and self.use_neural and any(
            tag in self.voice.lower() for tag in ("neural", "aria", "ava", "jenny")
        )

        if not is_neural and not self._espeak_binary and not self._piper_model_path:
            logger.warning("No TTS engine available on system.")
            return False

        def _run_synthesis() -> None:
            with self._lock:
                self._speech_seq += 1
                my_seq = self._speech_seq
                self._is_speaking = True
                if self._current_process and self._current_process.poll() is None:
                    try:
                        self._current_process.terminate()
                    except Exception:
                        pass

            played = False
            if is_neural:
                try:
                    played = self._speak_neural(spoken_text)
                except Exception as exc:
                    logger.debug("Neural TTS error: %s", exc)

            if not played and self._piper_model_path and self._player_binary:
                try:
                    played = self._speak_piper(spoken_text)
                except Exception as exc:
                    logger.debug("Piper TTS error: %s", exc)

            if not played and self._espeak_binary:
                try:
                    self._speak_espeak(spoken_text)
                except Exception as exc:
                    logger.error("espeak fallback error: %s", exc)

            time.sleep(0.3)
            callback: Optional[Callable[[], None]] = None
            with self._lock:
                if my_seq == self._speech_seq:
                    self._is_speaking = False
                    callback = self._on_speech_finished
            if callback is not None:
                try:
                    callback()
                except Exception as exc:
                    logger.debug("Speech-finished callback error: %s", exc)

        if non_blocking:
            thread = threading.Thread(target=_run_synthesis, daemon=True)
            thread.start()
            return True
        else:
            _run_synthesis()
            return True


DEFAULT_WHISPER_PROMPT = ""

DEFAULT_DISTRACTOR_WORDS: List[str] = [
    "the", "a", "an", "and", "is", "it", "to", "in", "that", "you", "this", "what",
    "for", "on", "are", "with", "so", "just", "yes", "yeah", "no", "okay", "ok",
    "next", "song", "play", "stop", "pause", "music", "volume", "check", "thanks",
    "six", "like", "make", "text", "relax", "complex", "taxes", "exact",
    "annex", "flex", "reflex", "index", "apex", "elect", "select", "correct",
    "direct", "detect", "protect", "expect", "inspect", "aspect", "affect",
    "effect", "extra", "expert", "exit", "exist", "explain", "express", "extend",
    "hello", "hi", "listen", "start", "up", "down", "off", "something",
]


class VoiceEngine:
    """Acoustic voice detector and multilingual command transcriber."""

    def __init__(
        self,
        model_path: str = DEFAULT_MODEL_PATH,
        sample_rate: int = 16000,
        wake_phrases: Optional[List[str]] = None,
        command_timeout: float = 4.0,
        silence_timeout: float = 0.8,
        whisper_model_size: str = "small",
        whisper_prompt: Optional[str] = None,
        chime_path: Optional[str] = None,
        tts_feedback: Optional[TTSFeedback] = None,
        on_wake_detected: Optional[Callable[[], None]] = None,
        on_command_captured: Optional[Callable[[str], None]] = None,
        on_listening_timeout: Optional[Callable[[], None]] = None,
        min_partial_streak: int = 1,
        on_notes_chunk_captured: Optional[Callable[[str], None]] = None,
        on_authorized_command: Optional[Callable[[str, int], None]] = None,
        speaker_verifier: Optional[SpeakerVerifier] = None,
    ) -> None:
        """Initialize Vosk wake recognizer, Whisper multilingual STT, and audio state."""
        self.sample_rate = sample_rate
        self.model_path = model_path
        self.wake_phrases = wake_phrases or ["hey kestrel", "kestrel"]
        self.command_timeout = command_timeout
        self.silence_timeout = silence_timeout
        self.whisper_model_size = whisper_model_size
        self.whisper_prompt = whisper_prompt or DEFAULT_WHISPER_PROMPT
        self.chime_path = chime_path or os.path.join(_REPO_ROOT, "assets", "wake_chime.wav")
        self.tts = tts_feedback

        self.on_wake_detected = on_wake_detected
        self.on_wake_claim: Optional[Callable[[float], bool]] = None
        self.on_command_captured = on_command_captured
        self.on_authorized_command = on_authorized_command
        self.on_listening_timeout = on_listening_timeout
        self.on_notes_chunk_captured = on_notes_chunk_captured
        self.min_partial_streak = min_partial_streak

        self._wake_word_enabled = True
        self._speaker_lock = False
        self._speaker_verifier = speaker_verifier or SpeakerVerifier(sample_rate=sample_rate)
        self._voice_gate = threading.Lock()
        self._voice_generation = 0
        self.state = VoiceState.LISTENING_FOR_WAKE_WORD
        self._command_start_time: float = 0.0
        self._last_speech_time: float = 0.0
        self._has_speech = False
        self._command_audio_buffer = bytearray()
        self._mute_until: float = 0.0
        self._ambient_energy: float = 0.0
        self._partial_wake_streak: int = 0
        self._silent_zero_chunks: int = 0
        self._last_rebind_time: float = 0.0
        self._active_input_source: Optional[str] = None

        self._is_running = False
        self._audio_stream = None
        self._audio_queue: queue.Queue[bytes] = queue.Queue()
        self._worker_thread: Optional[threading.Thread] = None
        self._notes_capture: NotesCapture | None = None
        self._notes_guard = threading.Lock()
        self._transcription_guard = threading.Lock()

        self._model = None
        self._wake_recognizer = None
        self._whisper_model = None
        self._init_models()

    @property
    def is_wake_word_enabled(self) -> bool:
        """Return True if wake-word detection is currently active."""
        return self._wake_word_enabled

    @property
    def can_transcribe(self) -> bool:
        return self._whisper_model is not None

    @property
    def speaker_lock_enabled(self) -> bool:
        with self._voice_gate:
            return self._speaker_lock

    def prepare_speaker_lock(self) -> None:
        self._speaker_verifier.prepare_lock()

    def set_speaker_lock(self, enabled: bool) -> None:
        """Apply a validated setting or restore a saved lock in its fail-closed state."""
        with self._voice_gate:
            if self._speaker_lock != enabled:
                self._speaker_lock = enabled
                self._voice_generation += 1

    def voice_dispatch_allowed(self, generation: Optional[int]) -> bool:
        with self._voice_gate:
            return self._wake_word_enabled and (
                generation == self._voice_generation if generation is not None else not self._speaker_lock
            )

    def _speaker_allows(self, pcm: bytes) -> bool:
        with self._voice_gate:
            locked = self._speaker_lock
            generation = self._voice_generation
        if locked:
            try:
                verified, _ = self._speaker_verifier.verify(pcm)
            except Exception:
                verified = False
            if not verified:
                return False
        return self.voice_dispatch_allowed(generation)

    def set_wake_word_enabled(self, enabled: bool) -> None:
        """Enable or disable active wake-word spotting from the microphone."""
        logger.info("Wake word detection toggled: enabled=%s", enabled)
        with self._voice_gate:
            if self._wake_word_enabled != enabled:
                self._voice_generation += 1
            self._wake_word_enabled = enabled
        if self.state == VoiceState.MEETING_NOTES:
            return
        self._partial_wake_streak = 0
        if not enabled:
            self.state = VoiceState.IDLE
            self._command_audio_buffer.clear()
            if self._wake_recognizer:
                self._wake_recognizer.Reset()
        else:
            self.state = VoiceState.LISTENING_FOR_WAKE_WORD
            self._mute_until = time.monotonic() + 0.8

    def _is_wake_phrase(self, text: str) -> bool:
        """Check if recognized text is a discrete, intentional wake phrase."""
        clean = text.lower().strip()
        if not clean:
            return False
        words = clean.split()
        unk_count = words.count("[unk]")
        meaningful_words = [w for w in words if w != "[unk]"]

        # Reject if multiple noise tokens, or buried in longer conversational sentences
        if unk_count > 1 or len(meaningful_words) > 2 or len(words) > 3:
            return False

        if not meaningful_words:
            return False

        clean_phrase = " ".join(meaningful_words)
        for phrase in self.wake_phrases:
            p_clean = phrase.lower().strip()
            if clean_phrase == p_clean:
                return True
            if clean_phrase in {f"hey {p_clean}", f"hi {p_clean}", f"ok {p_clean}", f"okay {p_clean}"}:
                return True
        return False

    def play_chime(self) -> None:
        """Play wake acknowledgement chime asynchronously and mute mic during playback."""
        if not self.chime_path or not os.path.exists(self.chime_path):
            return

        # Suppress mic processing for 420ms so chime and acoustic hardware latency are not ingested as speech
        self.mute_for(0.42)

        def _play() -> None:
            try:
                player = shutil.which("paplay") or shutil.which("pw-play") or shutil.which("aplay")
                if player:
                    subprocess.run(
                        [player, self.chime_path],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                    )
                elif sys.platform == "win32":
                    import winsound

                    winsound.PlaySound(self.chime_path, winsound.SND_FILENAME)
            except Exception as exc:
                logger.debug("Failed to play wake chime: %s", exc)

        threading.Thread(target=_play, daemon=True).start()

    def _init_models(self) -> None:
        """Load Vosk for low-CPU wake-word spotting and Whisper for multilingual STT."""
        # 1. Initialize Vosk keyword recognizer with wake phrases & distractor vocabulary
        if os.path.exists(self.model_path):
            try:
                import vosk

                vosk.SetLogLevel(-1)
                self._model = vosk.Model(self.model_path)
                grammar_list = list(dict.fromkeys(list(self.wake_phrases) + DEFAULT_DISTRACTOR_WORDS + ["[unk]"]))
                self._wake_recognizer = vosk.KaldiRecognizer(
                    self._model,
                    float(self.sample_rate),
                    json.dumps(grammar_list),
                )
                logger.info("Vosk wake-word recognizer loaded from %s.", self.model_path)
            except Exception as exc:
                logger.warning("Failed to initialize Vosk: %s", exc)
        else:
            logger.warning("Vosk wake-word model not found at %s; wake word disabled.", self.model_path)

        # 2. Initialize faster-whisper for all-language command recognition
        try:
            from faster_whisper import WhisperModel

            self._whisper_model = WhisperModel(
                self.whisper_model_size,
                device="cpu",
                compute_type="int8",
                cpu_threads=8,
            )
            logger.info("faster-whisper '%s' multilingual model loaded successfully with 8 threads.", self.whisper_model_size)
        except Exception as exc:
            logger.warning("Could not initialize faster-whisper: %s", exc)

    def mute_for(self, duration_sec: float) -> None:
        """Temporarily mute incoming microphone processing for duration_sec."""
        self._mute_until = max(self._mute_until, time.monotonic() + duration_sec)
        self._partial_wake_streak = 0
        if self._wake_recognizer:
            self._wake_recognizer.Reset()

    def process_audio_chunk(self, chunk: bytes) -> Optional[str]:
        """Process a single PCM 16kHz 16-bit mono audio chunk.

        Returns recognized command string when a command cycle completes, else None.
        """
        if self.state == VoiceState.MEETING_NOTES:
            capture = self._notes_capture
            if capture is not None and chunk:
                self._silent_zero_chunks = 0 if any(chunk) else self._silent_zero_chunks + 1
                capture.feed(chunk)
            return None

        # Return immediately if wake-word detection is disabled
        if not self._wake_word_enabled:
            return None

        now = time.monotonic()

        # Suppress processing while TTS is speaking or during acoustic cooldown
        if now < self._mute_until or (self.tts and self.tts.is_speaking()):
            self._partial_wake_streak = 0
            if self._wake_recognizer:
                self._wake_recognizer.Reset()
            return None

        # ---------------------------------------------------------------------
        # Phase 1: Listening for Wake Word ("Alexa")
        # ---------------------------------------------------------------------
        if self.state == VoiceState.LISTENING_FOR_WAKE_WORD:
            if not self._wake_recognizer:
                return None

            samples = np.frombuffer(chunk, dtype=np.int16)
            if len(samples) == 0:
                return None

            if int(np.max(np.abs(samples))) == 0:
                self._silent_zero_chunks += 1
            else:
                self._silent_zero_chunks = 0

            energy = float(np.mean(np.abs(samples)))
            # Dynamically track background noise floor with adaptive EMA
            if self._ambient_energy <= 0.0:
                self._ambient_energy = min(energy, 60.0)
            elif energy < self._ambient_energy:
                # Fast track downward when room is quieter
                self._ambient_energy = 0.90 * self._ambient_energy + 0.10 * energy
            else:
                # Slow track upward so speech does not push the noise floor up prematurely
                self._ambient_energy = 0.995 * self._ambient_energy + 0.005 * energy

            # Voice activity gating: keep feeding Vosk full speech context (only skip near-silence),
            # while using adaptive threshold to gate fast partial-streak triggers.
            threshold = max(60.0, self._ambient_energy * 1.10)
            above_threshold = energy >= threshold
            if energy < 10.0:
                self._partial_wake_streak = 0
                return None

            # Check both completed waveform and streaming partial hypothesis for fast wake detection
            if self._wake_recognizer.AcceptWaveform(chunk):
                res_str = self._wake_recognizer.Result()
                self._partial_wake_streak = 0
                if isinstance(res_str, str):
                    res = json.loads(res_str)
                    text = res.get("text", "")
                    if self._is_wake_phrase(text):
                        logger.info("Wake word matched from utterance: '%s'", text)
                        self._trigger_detected_wake(samples)
                        return None
            elif above_threshold:
                try:
                    part_str = self._wake_recognizer.PartialResult()
                    if isinstance(part_str, str):
                        partial = json.loads(part_str)
                        part_text = partial.get("partial", "")
                        if self._is_wake_phrase(part_text):
                            self._partial_wake_streak += 1
                            # Require consecutive chunks (>= 400-500ms) to filter out transient impulse noises
                            if self._partial_wake_streak >= self.min_partial_streak:
                                logger.info(
                                    "Wake word matched from partial streak: '%s' (streak=%d)",
                                    part_text,
                                    self._partial_wake_streak,
                                )
                                self._partial_wake_streak = 0
                                self._trigger_detected_wake(samples)
                                return None
                        else:
                            self._partial_wake_streak = 0
                except Exception as exc:
                    logger.debug("Error checking partial wake result: %s", exc)
            else:
                self._partial_wake_streak = max(0, self._partial_wake_streak - 1)

            return None

        # ---------------------------------------------------------------------
        # Phase 2: Recording Multilingual Audio for Command Utterance
        # ---------------------------------------------------------------------
        if self.state == VoiceState.RECORDING_COMMAND:
            self._command_audio_buffer.extend(chunk)

            # Energy check to detect active voice relative to dynamic ambient baseline
            samples = np.frombuffer(chunk, dtype=np.int16)
            if len(samples) > 0:
                energy = float(np.mean(np.abs(samples)))
                if energy > max(60.0, self._ambient_energy * 1.10):
                    self._last_speech_time = now
                    self._has_speech = True

            # Determine if utterance is ready to transcribe
            is_timeout = (now - self._command_start_time) > self.command_timeout
            is_silence_after_speech = self._has_speech and (now - self._last_speech_time) > self.silence_timeout and (now - self._command_start_time) > 1.2

            if is_timeout or is_silence_after_speech:
                with self._voice_gate:
                    generation = self._voice_generation
                cmd_text = self._transcribe_command_buffer()
                return cmd_text if self._finish_command(cmd_text, generation) else None

            return None

        return None

    def _trigger_detected_wake(self, samples: np.ndarray) -> None:
        if self.on_wake_claim:
            rms = float(np.sqrt(np.mean(samples.astype(np.float64) ** 2)))
            if not self.on_wake_claim(rms):
                if self._wake_recognizer:
                    self._wake_recognizer.Reset()
                return
        self._trigger_wake()

    def _trigger_wake(self) -> None:
        """Handle wake-word detection event."""
        if not self._wake_word_enabled or self.state == VoiceState.MEETING_NOTES:
            return
        logger.info("Wake word detected! Playing chime and activating command recording...")
        self.play_chime()
        self.state = VoiceState.RECORDING_COMMAND
        self._command_start_time = time.monotonic()
        self._last_speech_time = time.monotonic()
        self._has_speech = False
        self._partial_wake_streak = 0
        self._command_audio_buffer.clear()
        if self._wake_recognizer:
            self._wake_recognizer.Reset()
        if self.on_wake_detected:
            self.on_wake_detected()

    def _transcribe_command_buffer(self) -> str:
        """Transcribe accumulated audio buffer using Whisper across any language."""
        if len(self._command_audio_buffer) < (self.sample_rate * 2 * 0.4):  # < 0.4s
            return ""

        raw_bytes = bytes(self._command_audio_buffer)
        self._command_audio_buffer.clear()
        if not self._speaker_allows(raw_bytes):
            return ""
        with self._transcription_guard:
            return self._transcribe_pcm(raw_bytes, self.whisper_prompt)

    def _transcribe_pcm(self, raw_bytes: bytes, prompt: str, *, notes: bool = False) -> str:
        """Decode detached PCM. Live notes supply their own continuity prompt."""

        if self._whisper_model:
            try:
                audio_np = np.frombuffer(raw_bytes, dtype=np.int16).astype(np.float32) / 32768.0

                # Acoustic peak normalization for low-gain microphones
                peak = float(np.max(np.abs(audio_np)))
                if peak > 0.01:
                    audio_np = audio_np * (0.95 / peak)

                # Transcribe with VAD to remove silence/room noise
                segments, info = self._whisper_model.transcribe(
                    audio_np,
                    beam_size=3,
                    temperature=0.0,
                    initial_prompt=prompt or None,
                    without_timestamps=True,
                    vad_filter=True,
                    condition_on_previous_text=not notes,
                    vad_parameters=dict(min_silence_duration_ms=400),
                )
                text = " ".join(seg.text for seg in segments).strip()
                # Clean leading punctuation from Whisper (e.g. "... Channa Mereya")
                text = text.lstrip(".,!?¡¿-—_ ").strip()
                # Clean leading acoustic chime / breath artifacts (e.g. "up, ", "uh, ", "app, ")
                text = re.sub(r"^(?:up|app|uh|um|oh|ah)[,\s]+", "", text, flags=re.IGNORECASE).strip()

                # If language detector guessed an exotic language with low confidence (< 0.60),
                # re-decode in English to eliminate random foreign phonetic hallucination
                if (
                    info is not None
                    and hasattr(info, "language")
                    and hasattr(info, "language_probability")
                    and info.language not in ("en", "hi")
                    and info.language_probability < 0.60
                ):
                    logger.info("Low confidence language (%s: %.2f), re-decoding in English", info.language, info.language_probability)
                    en_segments, _ = self._whisper_model.transcribe(
                        audio_np,
                        language="en",
                        beam_size=3,
                        temperature=0.0,
                        initial_prompt=prompt or None,
                        without_timestamps=True,
                    )
                    text = " ".join(seg.text for seg in en_segments).strip().lstrip(".,!?¡¿-—_ ").strip()
                    text = re.sub(r"^(?:up|app|uh|um|oh|ah)[,\s]+", "", text, flags=re.IGNORECASE).strip()

                return text
            except Exception as exc:
                logger.error("Whisper transcription error: %s", exc)
                return ""
        return ""

    def set_notes_mode(self, enabled: bool) -> bool:
        """Start continuous capture, or drain accepted audio before leaving notes mode."""
        with self._notes_guard:
            if enabled:
                if self._notes_capture is not None:
                    return True
                if not self._whisper_model or self.state == VoiceState.MEETING_NOTES:
                    return False
                self._command_audio_buffer.clear()
                self._notes_capture = NotesCapture(
                    self.sample_rate, self._transcribe_notes, self._deliver_notes,
                    authorize_stop=self._authorize_notes_stop,
                )
                self.state = VoiceState.MEETING_NOTES
                return True
            capture, self._notes_capture = self._notes_capture, None
        if capture is not None:
            capture.finish()
        with self._notes_guard:
            if self.state == VoiceState.MEETING_NOTES and self._notes_capture is None:
                self.state = VoiceState.LISTENING_FOR_WAKE_WORD if self._wake_word_enabled else VoiceState.IDLE
                self.mute_for(0.8)
        return True

    def _transcribe_notes(self, data: bytes, prompt: str) -> str:
        with self._transcription_guard:
            if len(data) < self.sample_rate * 2 * 0.25:
                return ""
            return self._transcribe_pcm(data, prompt, notes=True)

    def _deliver_notes(self, text: str, stop: bool) -> None:
        if self.on_notes_chunk_captured is not None:
            if text:
                self.on_notes_chunk_captured(text)
            if stop:
                self.on_notes_chunk_captured("stop taking notes")

    def _authorize_notes_stop(self, data: bytes) -> bool:
        return self._speaker_allows(data[-self.sample_rate * 2 * 3:])

    def _finish_command(self, cmd_text: str, generation: int) -> bool:
        """Reset state back to wake-word detection and trigger callback."""
        self.state = VoiceState.LISTENING_FOR_WAKE_WORD if self._wake_word_enabled else VoiceState.IDLE
        self._command_audio_buffer.clear()
        self.mute_for(0.8)
        if self._wake_recognizer:
            self._wake_recognizer.Reset()

        if cmd_text and self.voice_dispatch_allowed(generation):
            logger.info("Multilingual command captured: '%s'", cmd_text)
            if self.on_authorized_command:
                self.on_authorized_command(cmd_text, generation)
            elif self.on_command_captured:
                self.on_command_captured(cmd_text)
            return True
        if self.on_listening_timeout:
            self.on_listening_timeout()
        return False

    def _get_default_input_source(self) -> Optional[str]:
        """Query default input source name (PipeWire on Linux, PortAudio on Windows)."""
        if sys.platform == "win32":
            try:
                import sounddevice as sd

                info = sd.query_devices(kind="input")
                name = str(info.get("name", "")).strip() if isinstance(info, dict) else ""
                return name or None
            except Exception:
                return None
        if not shutil.which("pactl"):
            return None
        try:
            res = subprocess.run(
                ["pactl", "get-default-source"],
                capture_output=True,
                text=True,
                timeout=0.5,
                check=False,
            )
            if res.returncode == 0:
                source = res.stdout.strip()
                return source or None
        except Exception:
            pass
        return None

    def _check_input_source_change(self) -> bool:
        """Rebind the audio stream if the system default microphone changed."""
        current = self._get_default_input_source()
        if not current:
            return False
        if self._active_input_source is None:
            self._active_input_source = current
            return False
        if current != self._active_input_source:
            logger.info(
                "Default audio source changed (%s -> %s); rebinding microphone stream...",
                self._active_input_source,
                current,
            )
            return self._reopen_audio_stream()
        return False

    def _open_audio_stream(self, sd_mod: Any) -> None:
        """Open (or reopen) the default 16 kHz mono input stream."""
        def _audio_callback(indata, frames, time_info, status):
            if status:
                logger.debug("Audio callback status: %s", status)
            self._audio_queue.put(bytes(indata))

        self._audio_stream = sd_mod.RawInputStream(
            samplerate=self.sample_rate,
            blocksize=4000,  # 0.25 second chunks at 16kHz
            dtype="int16",
            channels=1,
            callback=_audio_callback,
        )
        self._audio_stream.start()
        self._active_input_source = self._get_default_input_source()

    def _reopen_audio_stream(self) -> bool:
        """Recover from Bluetooth disconnect / stale PipeWire source by rebinding stream."""
        now = time.monotonic()
        if (now - self._last_rebind_time) < 5.0:
            return False
        self._last_rebind_time = now
        self._silent_zero_chunks = 0

        try:
            import sounddevice as sd
            if self._audio_stream is not None:
                try:
                    self._audio_stream.stop()
                    self._audio_stream.close()
                except Exception:
                    pass
                self._audio_stream = None
            logger.info("Audio input stream stalled/disconnected; rebinding default microphone...")
            self._open_audio_stream(sd)
            self._ambient_energy = 0.0
            return True
        except Exception as exc:
            logger.debug("Failed to rebind microphone stream: %s", exc)
            return False

    def start_listening(self) -> None:
        """Start background microphone capture thread using sounddevice."""
        if self._is_running:
            return

        import sounddevice as sd

        self._is_running = True
        self._silent_zero_chunks = 0
        self._open_audio_stream(sd)

        def _worker():
            last_chunk_at = time.monotonic()
            last_source_check_at = last_chunk_at
            while self._is_running:
                now = time.monotonic()
                if (now - last_source_check_at) >= 3.0:
                    last_source_check_at = now
                    if self._check_input_source_change():
                        last_chunk_at = time.monotonic()
                try:
                    chunk = self._audio_queue.get(timeout=0.2)
                    last_chunk_at = time.monotonic()
                    self.process_audio_chunk(chunk)
                    if self._silent_zero_chunks >= 16:
                        self._reopen_audio_stream()
                        last_chunk_at = time.monotonic()
                except queue.Empty:
                    if (time.monotonic() - last_chunk_at) >= 4.0:
                        self._reopen_audio_stream()
                        last_chunk_at = time.monotonic()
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
        self.set_notes_mode(False)
        logger.info("VoiceEngine microphone stream stopped.")
