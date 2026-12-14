import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest

from src.voice import enroll_voice
from src.voice.enroll_voice import save_voiceprint
from src.voice.speaker_verifier import (
    SpeakerVerificationError,
    SpeakerVerifier,
    enrollment_profile,
    enrollment_quality,
)


@pytest.fixture
def fake_model(monkeypatch, tmp_path):
    model = tmp_path / "model.onnx"
    model.write_bytes(b"fake ONNX model")
    session = MagicMock()
    session.get_inputs.return_value = [SimpleNamespace(name="feats", shape=["B", "T", 80], type="tensor(float)")]
    session.get_outputs.return_value = [SimpleNamespace(name="embs", shape=["B", 3])]
    session.run.return_value = [np.array([[3, 0, 0]], dtype=np.float32)]
    runtime = SimpleNamespace(SessionOptions=SimpleNamespace, InferenceSession=MagicMock(return_value=session))
    monkeypatch.setitem(sys.modules, "onnxruntime", runtime)
    verifier = SpeakerVerifier(model, tmp_path / "owner_voiceprint.npz")
    return verifier, session, runtime


def _speech():
    t = np.arange(16000) / 16000
    signal = (4000 * np.sin(2 * np.pi * 190 * t)).astype(np.int16)
    return np.concatenate((np.zeros(8000, dtype=np.int16), signal, np.zeros(8000, dtype=np.int16)))


def test_owner_scores_multiple_profiles_and_rejects_impostor(fake_model):
    verifier, session, runtime = fake_model
    save_voiceprint(verifier.profile_path, np.array([[0, 1, 0], [1, 0, 0]]), verifier.model_fingerprint)
    assert verifier.verify(_speech()) == (True, 1.0)
    assert runtime.InferenceSession.call_args.kwargs["providers"] == ["CPUExecutionProvider"]
    names, feed = session.run.call_args.args
    assert names == ["embs"]
    feats = feed["feats"]
    assert feats.shape[0] == 1 and feats.shape[2] == 80 and feats.dtype == np.float32
    assert np.allclose(feats.mean(axis=1), 0, atol=1e-5)
    session.run.return_value = [np.array([[0, 0, 1]], dtype=np.float32)]
    assert verifier.verify(_speech()) == (False, 0.0)


def test_short_silent_and_corrupted_voiceprint_fail_closed(fake_model):
    verifier, session, _ = fake_model
    assert verifier.verify(_speech()[:4000]) == (False, 0.0)
    assert verifier.verify(np.zeros(16000, dtype=np.int16)) == (False, 0.0)
    session.run.assert_not_called()
    save_voiceprint(verifier.profile_path, np.array([[1, 0, 0]]), verifier.model_fingerprint)
    verifier.prepare_lock()
    verifier.profile_path.chmod(0o600)
    verifier.profile_path.write_bytes(b"invalid archive")
    verifier.profile_path.chmod(0o400)
    assert verifier.verify(_speech()) == (False, 0.0)
    with pytest.raises(SpeakerVerificationError, match="invalid"):
        verifier.prepare_lock()


def test_enrollment_requires_consistent_clean_samples_and_cannot_replace_profile(fake_model):
    verifier, _, _ = fake_model
    enrollment_quality(_speech())
    with pytest.raises(SpeakerVerificationError):
        enrollment_quality(np.full(16000, 32767, dtype=np.int16))
    coherent = np.array([[1, i / 100, 0] for i in range(5)])
    profile = enrollment_profile(coherent)
    save_voiceprint(verifier.profile_path, profile, verifier.model_fingerprint)
    original = verifier.profile_path.read_bytes()
    assert os.stat(verifier.profile_path).st_mode & 0o777 == 0o400
    with pytest.raises(FileExistsError):
        save_voiceprint(verifier.profile_path, profile, verifier.model_fingerprint)
    assert verifier.profile_path.read_bytes() == original
    coherent[0] = (0, 0, 1)
    with pytest.raises(SpeakerVerificationError, match="did not match"):
        enrollment_profile(coherent)


def test_enrollment_cli_refuses_existing_profile_before_using_microphone(fake_model, monkeypatch):
    verifier, _, _ = fake_model
    save_voiceprint(verifier.profile_path, np.array([[1, 0, 0]]), verifier.model_fingerprint)
    monkeypatch.setattr(enroll_voice, "owner_voiceprint_path", lambda: verifier.profile_path)
    model = MagicMock()
    monkeypatch.setattr(enroll_voice, "SpeakerVerifier", model)
    assert enroll_voice.main([]) == 1
    model.assert_not_called()
    with pytest.raises(SystemExit) as outcome:
        enroll_voice.main(["--force"])
    assert outcome.value.code == 2
