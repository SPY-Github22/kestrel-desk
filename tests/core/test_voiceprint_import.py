import base64
import io
import json

import numpy as np
import pytest

from src.core.voiceprint_import import decode_voiceprint
from src.voice.speaker_verifier import write_voiceprint


def test_imports_desktop_voiceprint():
    target = io.BytesIO()
    write_voiceprint(target, np.array([[3.0, 4.0]], dtype=np.float32), "a" * 64)
    result = json.loads(decode_voiceprint(base64.b64encode(target.getvalue()).decode("ascii")))
    assert result["version"] == 1
    assert result["model_sha256"] == "a" * 64
    assert result["embeddings"][0] == pytest.approx([0.6, 0.8])


@pytest.mark.parametrize("values", [np.array([[float("nan")]], dtype=np.float32), np.array([{}], dtype=object)])
def test_rejects_nonfinite_or_pickled_embeddings(values):
    target = io.BytesIO()
    np.savez(target, version=1, model_sha256="a" * 64, embeddings=values)
    with pytest.raises(ValueError):
        decode_voiceprint(base64.b64encode(target.getvalue()).decode("ascii"))
