"""Unit tests for SongRecognizer module."""

import asyncio
from pathlib import Path
import tempfile
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from src.voice.song_recognizer import RecognizedSong, SongRecognizer


def test_recognized_song_query():
    song = RecognizedSong(title="Believer", artist="Imagine Dragons")
    assert song.query == "Believer Imagine Dragons"

    song_no_artist = RecognizedSong(title="Instrumental Beat", artist="")
    assert song_no_artist.query == "Instrumental Beat"


def test_record_audio_samples_dual_success(tmp_path):
    recognizer = SongRecognizer(sample_duration=3.0)

    def fake_subprocess_run(cmd, *args, **kwargs):
        (tmp_path / "desktop.wav").write_bytes(b"RIFF" + b"\x00" * 2000)
        (tmp_path / "mic.wav").write_bytes(b"RIFF" + b"\x00" * 2000)
        res = MagicMock()
        res.returncode = 0
        return res

    with patch("subprocess.run", side_effect=fake_subprocess_run):
        desktop, mic = recognizer.record_audio_samples(duration_sec=3.0, target_dir=tmp_path)
        assert desktop is not None
        assert mic is not None
        assert desktop.exists()
        assert mic.exists()


def test_record_audio_samples_fallback(tmp_path):
    recognizer = SongRecognizer(sample_duration=3.0)

    call_count = 0

    def fake_subprocess_run(cmd, *args, **kwargs):
        nonlocal call_count
        call_count += 1
        res = MagicMock()
        if call_count == 1:
            # First dual call fails
            res.returncode = 1
        else:
            # Fallback single call succeeds
            (tmp_path / "desktop.wav").write_bytes(b"RIFF" + b"\x00" * 2000)
            res.returncode = 0
        return res

    with patch("subprocess.run", side_effect=fake_subprocess_run):
        desktop, mic = recognizer.record_audio_samples(duration_sec=3.0, target_dir=tmp_path)
        assert desktop is not None or mic is not None


def test_async_recognize_success(tmp_path):
    recognizer = SongRecognizer()
    fake_wav = tmp_path / "sample.wav"
    fake_wav.write_bytes(b"RIFF" + b"\x00" * 100)

    sample_shazam_payload = {
        "matches": [{"id": "123"}],
        "track": {
            "title": "Starboy",
            "subtitle": "The Weeknd",
            "key": "456",
            "genres": {"primary": "Pop"},
        },
    }

    mock_shazam_instance = MagicMock()
    mock_shazam_instance.recognize = AsyncMock(return_value=sample_shazam_payload)
    mock_shazam_instance.close = AsyncMock()

    with patch("src.voice.song_recognizer.Shazam", return_value=mock_shazam_instance):
        match = asyncio.run(recognizer._async_recognize(fake_wav))
        assert match is not None
        assert match.title == "Starboy"
        assert match.artist == "The Weeknd"
        assert match.genre == "Pop"
        assert match.shazam_key == "456"
        assert match.query == "Starboy The Weeknd"
        mock_shazam_instance.close.assert_awaited_once()


def test_async_recognize_no_match(tmp_path):
    recognizer = SongRecognizer()
    fake_wav = tmp_path / "silence.wav"
    fake_wav.write_bytes(b"RIFF" + b"\x00" * 100)

    sample_no_match = {"matches": [], "track": None}

    mock_shazam_instance = MagicMock()
    mock_shazam_instance.recognize = AsyncMock(return_value=sample_no_match)
    mock_shazam_instance.close = AsyncMock()

    with patch("src.voice.song_recognizer.Shazam", return_value=mock_shazam_instance):
        match = asyncio.run(recognizer._async_recognize(fake_wav))
        assert match is None
        mock_shazam_instance.close.assert_awaited_once()


def test_recognize_desktop_match(tmp_path):
    recognizer = SongRecognizer()
    desktop_file = tmp_path / "desktop.wav"
    desktop_file.write_bytes(b"RIFF" + b"\x00" * 2000)
    mic_file = tmp_path / "mic.wav"
    mic_file.write_bytes(b"RIFF" + b"\x00" * 2000)

    expected_song = RecognizedSong(title="Counting Stars", artist="OneRepublic")

    def mock_exec(coro):
        coro.close()
        return expected_song

    with patch.object(recognizer, "record_audio_samples", return_value=(desktop_file, mic_file)), \
         patch.object(recognizer, "_execute_coro", side_effect=mock_exec) as mock_exec_call:
        result = recognizer.recognize(duration_sec=3.0)
        assert result == expected_song
        # Should have returned on desktop match without needing mic
        assert mock_exec_call.call_count == 1


def test_recognize_mic_match_fallback(tmp_path):
    recognizer = SongRecognizer()
    desktop_file = tmp_path / "desktop.wav"
    desktop_file.write_bytes(b"RIFF" + b"\x00" * 2000)
    mic_file = tmp_path / "mic.wav"
    mic_file.write_bytes(b"RIFF" + b"\x00" * 2000)

    expected_song = RecognizedSong(title="Tum Hi Ho", artist="Arijit Singh")

    # Desktop returns None, Mic returns expected_song
    responses = [None, expected_song]

    def mock_exec(coro):
        coro.close()
        return responses.pop(0)

    with patch.object(recognizer, "record_audio_samples", return_value=(desktop_file, mic_file)), \
         patch.object(recognizer, "_execute_coro", side_effect=mock_exec) as mock_exec_call:
        result = recognizer.recognize(duration_sec=3.0)
        assert result == expected_song
        assert mock_exec_call.call_count == 2


def test_recognize_none_matched(tmp_path):
    recognizer = SongRecognizer()
    desktop_file = tmp_path / "desktop.wav"
    desktop_file.write_bytes(b"RIFF" + b"\x00" * 2000)
    mic_file = tmp_path / "mic.wav"
    mic_file.write_bytes(b"RIFF" + b"\x00" * 2000)

    def mock_exec(coro):
        coro.close()
        return None

    with patch.object(recognizer, "record_audio_samples", return_value=(desktop_file, mic_file)), \
         patch.object(recognizer, "_execute_coro", side_effect=mock_exec):
        result = recognizer.recognize(duration_sec=3.0)
        assert result is None


def test_recognize_singing_fallback(tmp_path):
    mock_transcriber = MagicMock(return_value="cause baby you're a firework")
    recognizer = SongRecognizer(whisper_transcriber=mock_transcriber)

    desktop_file = tmp_path / "desktop.wav"
    desktop_file.write_bytes(b"RIFF" + b"\x00" * 2000)
    mic_file = tmp_path / "mic.wav"
    mic_file.write_bytes(b"RIFF" + b"\x00" * 2000)

    def mock_exec(coro):
        coro.close()
        return None

    with patch.object(recognizer, "record_audio_samples", return_value=(desktop_file, mic_file)), \
         patch.object(recognizer, "_execute_coro", side_effect=mock_exec):
        result = recognizer.recognize(duration_sec=3.0)
        assert result is not None
        assert result.title == "cause baby you're a firework"
        assert result.query == "cause baby you're a firework"
        mock_transcriber.assert_called_once_with(str(mic_file))
