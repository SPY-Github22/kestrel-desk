"""Create the local owner voiceprint from five guided terminal recordings."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path
from typing import Sequence

import numpy as np

from src.voice.speaker_verifier import (
    SAMPLE_RATE,
    SpeakerVerificationError,
    SpeakerVerifier,
    enrollment_profile,
    enrollment_quality,
    owner_voiceprint_path,
    write_voiceprint,
)

_PHRASES = (
    "Remind me to check the build",
    "The quick brown fox jumped over the fence",
    "Today I am working at my desk",
    "Please open the notes I edited this morning",
    "What time is it right now",
)
_SECONDS = 3.5


def save_voiceprint(path: Path, embeddings: np.ndarray, fingerprint: str) -> None:
    """Publish a complete, read-only profile using a no-replace hard link."""
    if os.path.lexists(path):
        raise FileExistsError(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    staged = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".owner-voice-", delete=False) as handle:
            staged = handle.name
            write_voiceprint(handle, embeddings, fingerprint)
            handle.flush()
            os.fchmod(handle.fileno(), 0o400)
            os.fsync(handle.fileno())
        os.link(staged, path)
    finally:
        if staged is not None:
            os.unlink(staged)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Enroll the Mini Alexa owner's voice on this device.")
    parser.add_argument("--device", help="Optional sounddevice microphone name or numeric ID")
    args = parser.parse_args(argv)
    path = owner_voiceprint_path()
    if os.path.lexists(path):
        print(f"An owner voiceprint already exists at {path}.", file=sys.stderr)
        return 1
    if not sys.stdin.isatty():
        print("Start voice enrollment from an interactive terminal.", file=sys.stderr)
        return 1

    verifier = SpeakerVerifier(profile_path=path)
    try:
        verifier.prepare_model()
        import sounddevice as sd
    except (SpeakerVerificationError, ImportError, OSError) as exc:
        print(f"Enrollment could not start. {exc}", file=sys.stderr)
        return 1

    device = int(args.device) if args.device and args.device.isdecimal() else args.device
    print("Record these five phrases in your normal voice. Press Enter before each recording.")
    print("Only the speaker embedding is saved. Recordings stay in memory.")
    embeddings = []
    try:
        for index, phrase in enumerate(_PHRASES, start=1):
            while True:
                input(f"\n{index}/5  {phrase}\nPress Enter to record. ")
                print("Speak now.", flush=True)
                samples = sd.rec(
                    round(_SECONDS * SAMPLE_RATE), samplerate=SAMPLE_RATE, channels=1,
                    dtype="int16", device=device,
                )
                status = sd.wait()
                if status:
                    print("The microphone dropped audio. Try again.")
                    continue
                audio = samples[:, 0]
                try:
                    enrollment_quality(audio)
                    embeddings.append(verifier.compute_embedding(audio))
                except SpeakerVerificationError as exc:
                    print(exc)
                    continue
                print("Sample accepted.")
                break
        profile = enrollment_profile(np.stack(embeddings))
        save_voiceprint(path, profile, verifier.model_fingerprint)
    except (EOFError, KeyboardInterrupt):
        print("\nEnrollment cancelled.", file=sys.stderr)
        return 1
    except FileExistsError:
        print(f"An owner voiceprint already exists at {path}.", file=sys.stderr)
        return 1
    except (SpeakerVerificationError, OSError, sd.PortAudioError) as exc:
        print(f"Enrollment failed. {exc}", file=sys.stderr)
        return 1
    print(f"Saved the owner voiceprint at {path}. Say 'only listen to me' to enable speaker lock.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
