from threading import Event
from unittest.mock import MagicMock

import numpy as np

from src.voice.notes_capture import NotesCapture
from src.voice.voice_engine import VoiceEngine, VoiceState


def test_continuous_audio_queues_while_previous_chunk_transcribes_and_flushes_after_stop():
    entered, release = Event(), Event()
    calls, delivered = [], []

    def transcribe(data, prompt):
        calls.append((len(data), prompt))
        if len(calls) == 1:
            entered.set()
            assert release.wait(2)
            return "Um we should ship purple widgets"
        return "We agreed on February"

    capture = NotesCapture(100, transcribe, lambda text, stop: delivered.append((text, stop)))
    speech = np.full(25, 1000, dtype=np.int16).tobytes()
    quiet = bytes(50)
    capture.feed(speech)
    for _ in range(5):
        capture.feed(quiet)
    assert entered.wait(2)
    capture.feed(speech)
    release.set()
    capture.finish()
    assert [entry[0] for entry in delivered] == ["Um we should ship purple widgets", "We agreed on February"]
    assert calls[1] == (50, "we should ship purple widgets")


def test_notes_mode_never_uses_normal_wake_chime_or_tts_suppression(monkeypatch):
    monkeypatch.setattr(VoiceEngine, "_init_models", lambda self: None)
    phrases = []
    engine = VoiceEngine(sample_rate=100, tts_feedback=MagicMock(), on_notes_chunk_captured=phrases.append)
    engine._whisper_model = MagicMock()
    engine._transcribe_pcm = MagicMock(return_value="Alexa stop taking notes")
    engine.play_chime = MagicMock()
    assert engine.set_notes_mode(True)
    engine._trigger_wake()
    for _ in range(48):
        engine.process_audio_chunk(np.full(25, 1000, dtype=np.int16).tobytes())
    engine.set_notes_mode(False)
    assert phrases == ["stop taking notes"]
    assert engine.state == VoiceState.LISTENING_FOR_WAKE_WORD
    engine.play_chime.assert_not_called()


def test_notes_ignores_unverified_stop_without_ending_the_session():
    lines = iter(["The next milestone is ready. Alexa stop taking notes", "The rollout is next", "Alexa stop taking notes"])
    allowed = iter([False, True])
    delivered = []
    capture = NotesCapture(
        100, lambda *_: next(lines), lambda text, stop: delivered.append((text, stop)),
        authorize_stop=lambda _: next(allowed),
    )
    for _ in range(3):
        capture.feed(np.full(25, 1000, dtype=np.int16).tobytes())
        capture.feed(bytes(250))
    capture.finish()
    assert delivered == [("The next milestone is ready.", False), ("The rollout is next", False), ("", True)]
