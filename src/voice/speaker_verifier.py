"""Offline owner verification using a WeSpeaker-compatible ONNX model."""

from __future__ import annotations

import hashlib
import logging
import math
import os
import stat
import threading
import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)
MODEL_PATH = Path(__file__).resolve().parents[2] / "models" / "speaker_embed.onnx"
SAMPLE_RATE = 16000
_PROFILE_MAX_BYTES = 1024 * 1024
_MIN_PCM_SECONDS = 0.4
_MIN_RMS = 100.0
_SCHEMA_VERSION = 1


class SpeakerVerificationError(ValueError):
    pass


def owner_voiceprint_path() -> Path:
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return data / "mini-alexa" / "owner_voiceprint.npz"


def _normalize_rows(matrix: np.ndarray) -> np.ndarray:
    normalized = np.asarray(matrix, dtype=np.float32)
    if normalized.ndim != 2 or not normalized.size or not np.isfinite(normalized).all():
        raise SpeakerVerificationError("The speaker embeddings are invalid.")
    norms = np.linalg.norm(normalized, axis=1, keepdims=True)
    if not np.isfinite(norms).all() or (norms <= 1e-8).any():
        raise SpeakerVerificationError("The speaker embeddings are invalid.")
    return normalized / norms


def _pcm_samples(pcm: bytes | np.ndarray) -> np.ndarray:
    if isinstance(pcm, bytes):
        pcm = np.frombuffer(pcm, dtype="<i2")
    audio = np.asarray(pcm)
    if audio.dtype != np.int16 or audio.ndim != 1:
        raise SpeakerVerificationError("Expected mono int16 audio.")
    return audio.astype(np.float32)


def voiced_pcm(audio: np.ndarray, rate: int) -> tuple[np.ndarray, float, float]:
    """Trim quiet edges and return the signal, voiced seconds, and approximate SNR."""
    block = max(1, rate // 50)
    available = (len(audio) // block) * block
    if available < rate * _MIN_PCM_SECONDS:
        raise SpeakerVerificationError("The clip is too short to verify.")
    frames = audio[:available].reshape(-1, block)
    centered = frames - frames.mean(axis=1, keepdims=True)
    rms = np.sqrt(np.mean(centered * centered, axis=1))
    noise = float(np.percentile(rms, 20))
    peak = float(np.percentile(rms, 90))
    active = np.flatnonzero(rms >= max(_MIN_RMS, peak * 0.12))
    voiced_seconds = len(active) * block / rate
    if voiced_seconds < _MIN_PCM_SECONDS:
        raise SpeakerVerificationError("The clip is too quiet or has too little speech.")
    start = max(0, active[0] - 2) * block
    stop = (active[-1] + 3) * block
    snr_db = 20 * math.log10(max(1.0, peak) / max(1.0, noise))
    return audio[start:stop], voiced_seconds, snr_db


def enrollment_quality(samples: np.ndarray) -> None:
    audio = _pcm_samples(samples)
    if np.mean(np.abs(audio) >= 32760) > 0.005:
        raise SpeakerVerificationError("The microphone clipped. Move back or lower its gain.")
    _, seconds, snr = voiced_pcm(audio, SAMPLE_RATE)
    if seconds < 0.8:
        raise SpeakerVerificationError("Speak for at least a second.")
    if snr < 12:
        raise SpeakerVerificationError("Background noise is too close to your voice. Try a quieter recording.")


@lru_cache(maxsize=1)
def _mel_bank() -> np.ndarray:
    fft_size = 512
    low, high = 1127 * np.log1p(np.array([20, SAMPLE_RATE / 2]) / 700)
    edges = np.linspace(low, high, 82)
    mel = 1127 * np.log1p(np.fft.rfftfreq(fft_size, 1 / SAMPLE_RATE) / 700)[:, None]
    rising = (mel - edges[:-2]) / (edges[1:-1] - edges[:-2])
    falling = (edges[2:] - mel) / (edges[2:] - edges[1:-1])
    return np.maximum(0, np.minimum(rising, falling)).astype(np.float32)


def compute_fbank(audio: np.ndarray) -> np.ndarray:
    """Compute 80-bin log-Mel features with the WeSpeaker inference frontend."""
    windows = np.lib.stride_tricks.sliding_window_view(audio, 400)[::160].copy()
    windows -= windows.mean(axis=1, keepdims=True)
    windows[:, 1:] -= 0.97 * windows[:, :-1].copy()
    windows[:, 0] *= 0.03
    windows *= np.hamming(400).astype(np.float32)
    spectrum = np.fft.rfft(windows, n=512)
    power = np.abs(spectrum) ** 2
    mel = np.log(np.maximum(power @ _mel_bank(), np.finfo(np.float32).eps))
    mean = mel.mean(axis=0, keepdims=True, dtype=np.float64)
    return (mel - mean)[None].astype(np.float32)


def enrollment_profile(embeddings: np.ndarray, threshold: float = 0.72) -> np.ndarray:
    """Reject inconsistent phrases and produce one normalized device profile."""
    unit = _normalize_rows(embeddings)
    if len(unit) != 5:
        raise SpeakerVerificationError("Enrollment requires five voice samples.")
    total = unit.sum(axis=0, keepdims=True)
    others = _normalize_rows(total - unit)
    if np.any(np.sum(unit * others, axis=1) < threshold):
        raise SpeakerVerificationError("The five samples did not match consistently. Record them again.")
    return _normalize_rows(total)


class SpeakerVerifier:
    def __init__(
        self, model_path: Path | str = MODEL_PATH, profile_path: Path | str | None = None, *,
        sample_rate: int = SAMPLE_RATE,
    ) -> None:
        self.model_path = Path(model_path)
        self.profile_path = Path(profile_path) if profile_path is not None else owner_voiceprint_path()
        self.sample_rate = sample_rate
        self._lock = threading.Lock()
        self._session: Any = None
        self._fingerprint = ""
        self._input_name = ""
        self._output_name = ""
        self._embedding_width = 0

    @property
    def model_fingerprint(self) -> str:
        self.prepare_model()
        return self._fingerprint

    def prepare_model(self) -> None:
        with self._lock:
            if self._session is not None:
                return
            if not self.model_path.is_file():
                raise SpeakerVerificationError("Install the speaker model at models/speaker_embed.onnx first.")
            try:
                import onnxruntime as ort

                model = self.model_path.read_bytes()
                options = ort.SessionOptions()
                options.intra_op_num_threads = 1
                options.inter_op_num_threads = 1
                session = ort.InferenceSession(model, sess_options=options, providers=["CPUExecutionProvider"])
                inputs, outputs = session.get_inputs(), session.get_outputs()
                if (
                    len(inputs) != 1 or inputs[0].type != "tensor(float)"
                    or len(inputs[0].shape) != 3 or inputs[0].shape[-1] != 80
                ):
                    raise ValueError("invalid speaker model input")
                output = next((candidate for candidate in outputs if candidate.name == "embs"), None)
                if output is None and len(outputs) == 1:
                    output = outputs[0]
                if output is None or len(output.shape) != 2 or not isinstance(output.shape[-1], int):
                    raise ValueError("invalid speaker model output")
            except Exception as exc:
                raise SpeakerVerificationError("The CPU speaker model could not be loaded.") from exc
            self._fingerprint = hashlib.sha256(model).hexdigest()
            self._input_name = inputs[0].name
            self._output_name = output.name
            self._embedding_width = output.shape[-1]
            self._session = session

    def _profiles(self) -> np.ndarray:
        if not self.profile_path.exists():
            raise SpeakerVerificationError("Enroll your voice from a terminal with .venv/bin/python -m src.voice.enroll_voice.")
        self.prepare_model()
        try:
            fd = os.open(self.profile_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as handle:
                info = os.fstat(handle.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o400:
                    raise ValueError("invalid voiceprint ownership or permissions")
                if info.st_size > _PROFILE_MAX_BYTES:
                    raise ValueError("voiceprint size limit")
                with zipfile.ZipFile(handle) as archive:
                    contents = archive.infolist()
                    if len(contents) != 3 or sum(entry.file_size for entry in contents) > _PROFILE_MAX_BYTES:
                        raise ValueError("voiceprint storage limit")
                handle.seek(0)
                with np.load(handle, allow_pickle=False) as payload:
                    if payload["version"].item() != _SCHEMA_VERSION or payload["model_sha256"].item() != self._fingerprint:
                        raise ValueError("voiceprint version or model mismatch")
                    profiles = _normalize_rows(payload["embeddings"])
                    if not 1 <= len(profiles) <= 16 or profiles.shape[1] != self._embedding_width:
                        raise ValueError("invalid voiceprint shape")
        except Exception as exc:
            raise SpeakerVerificationError("The owner voiceprint is invalid or belongs to a different model.") from exc
        return profiles

    def prepare_lock(self) -> None:
        """Validate the model and the owner profile before enabling the lock."""
        self._profiles()

    def compute_embedding(self, pcm_int16: bytes | np.ndarray) -> np.ndarray:
        pcm, _, _ = voiced_pcm(_pcm_samples(pcm_int16), self.sample_rate)
        if self.sample_rate != SAMPLE_RATE:
            from scipy.signal import resample_poly

            divisor = math.gcd(SAMPLE_RATE, self.sample_rate)
            pcm = resample_poly(pcm, SAMPLE_RATE // divisor, self.sample_rate // divisor)
        self.prepare_model()
        embedding, = self._session.run([self._output_name], {self._input_name: compute_fbank(pcm)})
        unit = _normalize_rows(embedding)
        if unit.shape != (1, self._embedding_width):
            raise SpeakerVerificationError("The speaker model returned an unexpected embedding.")
        return unit[0]

    def verify(self, pcm_int16: bytes | np.ndarray, threshold: float = 0.62) -> tuple[bool, float]:
        try:
            # Re-read the small profile to fail closed if it becomes corrupt after activation.
            embedding = self.compute_embedding(pcm_int16)
            score = float(np.clip(np.max(self._profiles() @ embedding), -1.0, 1.0))
        except Exception as exc:
            logger.debug("Speaker verification rejected audio: %s", type(exc).__name__)
            return False, 0.0
        return score >= threshold, score


def write_voiceprint(handle, embeddings: np.ndarray, fingerprint: str) -> None:
    np.savez(handle, version=_SCHEMA_VERSION, model_sha256=fingerprint, embeddings=_normalize_rows(embeddings))
