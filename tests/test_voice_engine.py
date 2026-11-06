"""Unit tests for VoiceEngine and TTSFeedback."""

import json
from unittest.mock import MagicMock, patch

import pytest
from src.voice_engine import TTSFeedback, VoiceEngine, VoiceState


def test_tts_empty_or_no_binary():
    tts = TTSFeedback()
    assert tts.speak("") is False
    assert tts.speak("   ") is False

    tts_no_bin = TTSFeedback(tts_binary="/nonexistent/binary")
    assert tts_no_bin.speak("hello") is False


def test_tts_speak_execution():
    tts = TTSFeedback(voice="en-us", speed=150, pitch=60, tts_binary="/usr/bin/espeak-ng")
    with patch("subprocess.Popen") as mock_popen:
        mock_proc = MagicMock()
        mock_popen.return_value = mock_proc

        success = tts.speak("Playing Bohemian Rhapsody", non_blocking=False)
        assert success is True
        mock_popen.assert_called_once_with(
            ["/usr/bin/espeak-ng", "-v", "en-us", "-s", "150", "-p", "60", "Playing Bohemian Rhapsody"],
            stdout=-3,  # subprocess.DEVNULL
            stderr=-3,
        )


def test_voice_engine_suppression_while_speaking():
    mock_tts = MagicMock()
    mock_tts.is_speaking.return_value = True

    engine = VoiceEngine(model_path="/nonexistent/model", tts_feedback=mock_tts)
    mock_wake_rec = MagicMock()
    engine._wake_recognizer = mock_wake_rec

    dummy_chunk = b"\x00" * 3200
    res = engine.process_audio_chunk(dummy_chunk)

    assert res is None
    # AcceptWaveform should not have been called because audio was suppressed while speaking
    mock_wake_rec.AcceptWaveform.assert_not_called()
    mock_wake_rec.Reset.assert_called_once()


def test_voice_engine_wake_detection():
    engine = VoiceEngine(model_path="/nonexistent/model")
    # Mock internal recognizers
    mock_wake_rec = MagicMock()
    mock_cmd_rec = MagicMock()
    engine._wake_recognizer = mock_wake_rec
    engine._command_recognizer = mock_cmd_rec

    wake_called = []
    engine.on_wake_detected = lambda: wake_called.append(True)

    # Simulate wake word "alexa" returned in Result()
    mock_wake_rec.AcceptWaveform.return_value = True
    mock_wake_rec.Result.return_value = json.dumps({"text": "alexa"})

    dummy_chunk = b"\x00" * 3200
    res = engine.process_audio_chunk(dummy_chunk)

    assert res is None
    assert engine.state == VoiceState.RECORDING_COMMAND
    assert len(wake_called) == 1
    mock_cmd_rec.Reset.assert_called_once()


def test_voice_engine_command_capture():
    engine = VoiceEngine(model_path="/nonexistent/model")
    mock_wake_rec = MagicMock()
    mock_cmd_rec = MagicMock()
    engine._wake_recognizer = mock_wake_rec
    engine._command_recognizer = mock_cmd_rec

    commands_captured = []
    engine.on_command_captured = lambda cmd: commands_captured.append(cmd)

    # Set state into RECORDING_COMMAND
    engine.state = VoiceState.RECORDING_COMMAND
    engine._command_start_time = 100.0
    engine._last_speech_time = 100.0

    # Simulate command "play hotel california" recognized
    mock_cmd_rec.AcceptWaveform.return_value = True
    mock_cmd_rec.Result.return_value = json.dumps({"text": "play hotel california"})

    dummy_chunk = b"\x00" * 3200
    with patch("time.monotonic", return_value=101.0):
        res = engine.process_audio_chunk(dummy_chunk)

    assert res == "play hotel california"
    assert engine.state == VoiceState.LISTENING_FOR_WAKE_WORD
    assert commands_captured == ["play hotel california"]


def test_voice_engine_timeout():
    engine = VoiceEngine(model_path="/nonexistent/model", command_timeout=3.0)
    mock_wake_rec = MagicMock()
    mock_cmd_rec = MagicMock()
    engine._wake_recognizer = mock_wake_rec
    engine._command_recognizer = mock_cmd_rec

    timeouts = []
    engine.on_listening_timeout = lambda: timeouts.append(True)

    engine.state = VoiceState.RECORDING_COMMAND
    engine._command_start_time = 100.0
    mock_cmd_rec.FinalResult.return_value = json.dumps({"text": ""})

    dummy_chunk = b"\x00" * 3200
    with patch("time.monotonic", return_value=105.0):  # 5 seconds elapsed > 3.0s timeout
        res = engine.process_audio_chunk(dummy_chunk)

    assert res is None
    assert engine.state == VoiceState.LISTENING_FOR_WAKE_WORD
    assert len(timeouts) == 1
