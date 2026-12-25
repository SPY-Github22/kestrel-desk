"""Unit tests for VoiceEngine and TTSFeedback."""

import json
import sys
from unittest.mock import MagicMock, patch

import pytest
from src.voice.voice_engine import TTSFeedback, VoiceEngine, VoiceState


def test_tts_empty_or_no_binary():
    tts = TTSFeedback()
    assert tts.speak("") is False
    assert tts.speak("   ") is False

    tts_no_bin = TTSFeedback(tts_binary="/nonexistent/binary", piper_model_path="")
    assert tts_no_bin.speak("hello") is False


def test_tts_format_spoken_text():
    assert TTSFeedback.format_spoken_text("Shut up Pragnay") == "Shut up Prag-nay"
    assert TTSFeedback.format_spoken_text("pragnay is cool") == "Prag-nay is cool"
    assert TTSFeedback.format_spoken_text("Hello Pranay") == "Hello Prah-nay"
    assert TTSFeedback.format_spoken_text("Regular English words") == "Regular English words"


def test_tts_speak_execution():
    tts = TTSFeedback(voice="en-us", speed=150, pitch=60, tts_binary="/usr/bin/espeak-ng")
    tts._player_binary = None
    with patch("subprocess.Popen") as mock_popen:
        mock_proc = MagicMock()
        mock_popen.return_value = mock_proc

        success = tts.speak("Playing Bohemian Rhapsody", non_blocking=False)
        assert success is True
        mock_popen.assert_called_once_with(
            ["/usr/bin/espeak-ng", "-v", "en-us", "-s", "150", "-p", "60", "--stdin"],
            stdin=-1,
            stdout=-3,  # subprocess.DEVNULL
            stderr=-3,
        )
        mock_proc.communicate.assert_called_once_with(b"Playing Bohemian Rhapsody", timeout=15.0)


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
    mock_wake_rec = MagicMock()
    engine._wake_recognizer = mock_wake_rec

    wake_called = []
    engine.on_wake_detected = lambda: wake_called.append(True)

    # Simulate default wake word "hey kestrel" returned in Result()
    mock_wake_rec.AcceptWaveform.return_value = True
    mock_wake_rec.Result.return_value = json.dumps({"text": "hey kestrel"})

    speech_chunk = b"\x50\x05" * 1600  # realistic speech amplitude
    res = engine.process_audio_chunk(speech_chunk)

    assert res is None
    assert engine.state == VoiceState.RECORDING_COMMAND
    assert len(wake_called) == 1


def test_voice_engine_wake_detection_partial():
    """Verify fast partial wake word detection triggers immediately without 2-second silence lag."""
    engine = VoiceEngine(model_path="/nonexistent/model", min_partial_streak=1)
    mock_wake_rec = MagicMock()
    engine._wake_recognizer = mock_wake_rec

    wake_called = []
    engine.on_wake_detected = lambda: wake_called.append(True)

    mock_wake_rec.AcceptWaveform.return_value = False
    mock_wake_rec.PartialResult.return_value = json.dumps({"partial": "hey kestrel"})

    speech_chunk = b"\x50\x00" * 1600  # amplitude 80

    # 1st chunk: triggers immediately upon recognizing the word
    res = engine.process_audio_chunk(speech_chunk)
    assert res is None
    assert engine.state == VoiceState.RECORDING_COMMAND
    assert len(wake_called) == 1


def test_voice_engine_wake_detection_partial_multi_streak():
    """Verify configurable streak requirement when min_partial_streak > 1."""
    engine = VoiceEngine(model_path="/nonexistent/model", min_partial_streak=2)
    mock_wake_rec = MagicMock()
    engine._wake_recognizer = mock_wake_rec

    wake_called = []
    engine.on_wake_detected = lambda: wake_called.append(True)

    mock_wake_rec.AcceptWaveform.return_value = False
    mock_wake_rec.PartialResult.return_value = json.dumps({"partial": "hey kestrel"})

    speech_chunk = b"\x50\x00" * 1600

    # 1st chunk: should not trigger yet
    res1 = engine.process_audio_chunk(speech_chunk)
    assert res1 is None
    assert engine.state == VoiceState.LISTENING_FOR_WAKE_WORD
    assert len(wake_called) == 0

    # 2nd consecutive chunk: triggers on streak=2
    res2 = engine.process_audio_chunk(speech_chunk)
    assert res2 is None
    assert engine.state == VoiceState.RECORDING_COMMAND
    assert len(wake_called) == 1


def test_voice_engine_rejects_distractors():
    """Verify distractor words, conversational sentences, and multi-[unk] noise do not trigger wake."""
    engine = VoiceEngine(model_path="/nonexistent/model")
    assert engine._is_wake_phrase("alexander") is False
    assert engine._is_wake_phrase("relax") is False
    assert engine._is_wake_phrase("next") is False
    assert engine._is_wake_phrase("check") is False
    # Multiple unknown noise tokens or long conversational sentences must be rejected
    assert engine._is_wake_phrase("[unk] [unk] hey kestrel") is False
    assert engine._is_wake_phrase("so i said hey kestrel to him") is False
    assert engine._is_wake_phrase("and then kestrel [unk]") is False
    # True wake phrases and natural single breath/onset tokens must pass (medium sensitivity)
    assert engine._is_wake_phrase("hey kestrel") is True
    assert engine._is_wake_phrase("kestrel") is True
    assert engine._is_wake_phrase("[unk] hey kestrel") is True
    assert engine._is_wake_phrase("hey kestrel [unk]") is True

    # Custom wake_phrases=["alexa", "hey alexa"] also works with the same distractor guards
    alexa_engine = VoiceEngine(model_path="/nonexistent/model", wake_phrases=["alexa", "hey alexa"])
    assert alexa_engine._is_wake_phrase("[unk] [unk] alexa") is False
    assert alexa_engine._is_wake_phrase("alexa") is True
    assert alexa_engine._is_wake_phrase("hey alexa") is True


def test_voice_engine_command_capture():
    engine = VoiceEngine(model_path="/nonexistent/model")
    mock_wake_rec = MagicMock()
    mock_whisper = MagicMock()
    engine._wake_recognizer = mock_wake_rec
    engine._whisper_model = mock_whisper

    commands_captured = []
    engine.on_command_captured = lambda cmd: commands_captured.append(cmd)

    # Set state into RECORDING_COMMAND
    engine.state = VoiceState.RECORDING_COMMAND
    engine._command_start_time = 100.0
    engine._last_speech_time = 100.0

    # Mock whisper transcribe returning "channa mere ya"
    mock_segment = MagicMock()
    mock_segment.text = "channa mere ya"
    mock_whisper.transcribe.return_value = ([mock_segment], None)

    # Feed enough audio (>0.4s) with simulated speech amplitude
    speech_chunk = b"\x50\x05" * 8000  # amplitude ~1360
    engine._command_audio_buffer.extend(speech_chunk)

    with patch("time.monotonic", return_value=109.0):  # trigger timeout
        res = engine.process_audio_chunk(speech_chunk)

    assert res == "channa mere ya"
    assert engine.state == VoiceState.LISTENING_FOR_WAKE_WORD
    assert commands_captured == ["channa mere ya"]


def test_voice_engine_timeout():
    engine = VoiceEngine(model_path="/nonexistent/model", command_timeout=3.0)
    mock_wake_rec = MagicMock()
    mock_whisper = MagicMock()
    engine._wake_recognizer = mock_wake_rec
    engine._whisper_model = mock_whisper

    timeouts = []
    engine.on_listening_timeout = lambda: timeouts.append(True)

    engine.state = VoiceState.RECORDING_COMMAND
    engine._command_start_time = 100.0
    mock_whisper.transcribe.return_value = ([], None)

    dummy_chunk = b"\x00" * 3200
    with patch("time.monotonic", return_value=105.0):  # 5s elapsed > 3.0s timeout
        res = engine.process_audio_chunk(dummy_chunk)

    assert res is None
    assert engine.state == VoiceState.LISTENING_FOR_WAKE_WORD
    assert len(timeouts) == 1


def test_voice_engine_wake_word_toggle():
    engine = VoiceEngine(model_path="/nonexistent/model")
    mock_wake_rec = MagicMock()
    engine._wake_recognizer = mock_wake_rec

    assert engine.is_wake_word_enabled is True

    # Disable wake word
    engine.set_wake_word_enabled(False)
    assert engine.is_wake_word_enabled is False
    assert engine.state == VoiceState.IDLE

    # Audio chunk should be ignored when disabled
    speech_chunk = b"\x50\x05" * 1600
    res = engine.process_audio_chunk(speech_chunk)
    assert res is None
    mock_wake_rec.AcceptWaveform.assert_not_called()

    # Re-enable wake word
    engine.set_wake_word_enabled(True)
    assert engine.is_wake_word_enabled is True
    assert engine.state == VoiceState.LISTENING_FOR_WAKE_WORD


def test_voice_engine_play_chime(tmp_path):
    dummy_chime = str(tmp_path / "chime.wav")
    with open(dummy_chime, "wb") as f:
        f.write(b"RIFFdummyWAVE")

    engine = VoiceEngine(model_path="/nonexistent/model", chime_path=dummy_chime)
    with patch("subprocess.run") as mock_run:
        engine.play_chime()
        import time
        time.sleep(0.05)  # allow background thread
        # Verify mute_for was called
        assert engine._mute_until > 0


def test_tts_neural_cached_playback(tmp_path):
    """Verify neural TTS uses cached audio when present and plays via player binary."""
    cache_dir = str(tmp_path / "tts_cache")
    tts = TTSFeedback(voice="en-US-AriaNeural", cache_dir=cache_dir, use_neural=True)
    tts._player_binary = "/usr/bin/mpv"

    # Pre-create cached file
    import hashlib
    import os
    key = hashlib.md5("en-US-AriaNeural:Playing Believer".encode("utf-8")).hexdigest()
    cached_file = os.path.join(cache_dir, f"{key}.mp3")
    with open(cached_file, "wb") as f:
        f.write(b"FAKE_MP3_DATA")

    with patch("subprocess.Popen") as mock_popen:
        mock_proc = MagicMock()
        mock_popen.return_value = mock_proc

        success = tts.speak("Playing Believer", non_blocking=False)
        assert success is True
        mock_popen.assert_called_once_with(
            ["/usr/bin/mpv", "--no-video", "--really-quiet", cached_file],
            stdout=-3,
            stderr=-3,
        )


def test_tts_neural_fallback_on_error(tmp_path):
    """Verify fallback to espeak occurs if neural synthesis fails."""
    cache_dir = str(tmp_path / "tts_cache")
    tts = TTSFeedback(voice="en-US-AriaNeural", cache_dir=cache_dir, tts_binary="/usr/bin/espeak-ng", use_neural=True)
    tts._player_binary = None

    # Mock _speak_neural raising an exception
    with patch.object(tts, "_speak_neural", return_value=False), patch("subprocess.Popen") as mock_popen:
        mock_proc = MagicMock()
        mock_popen.return_value = mock_proc

        success = tts.speak("Hello offline", non_blocking=False)
        assert success is True
        mock_popen.assert_called_once_with(
            ["/usr/bin/espeak-ng", "-v", "en-us+f3", "-s", "160", "-p", "55", "--stdin"],
            stdin=-1,
            stdout=-3,
            stderr=-3,
        )
        mock_proc.communicate.assert_called_once_with(b"Hello offline", timeout=15.0)


def test_voice_engine_language_redecode_on_low_confidence():
    """Verify that low-confidence exotic language detection triggers English re-decoding."""
    engine = VoiceEngine(model_path="/nonexistent/model")
    mock_whisper = MagicMock()
    engine._whisper_model = mock_whisper

    # Simulate first transcribe returning low confidence 'ur' (Urdu)
    mock_info = MagicMock()
    mock_info.language = "ur"
    mock_info.language_probability = 0.28
    mock_seg_bad = MagicMock()
    mock_seg_bad.text = "play and deliver"

    mock_seg_good = MagicMock()
    mock_seg_good.text = "play believer"

    mock_whisper.transcribe.side_effect = [
        ([mock_seg_bad], mock_info),   # First call (auto language)
        ([mock_seg_good], None),        # Second call (forced language='en')
    ]

    speech_chunk = b"\x50\x05" * 8000
    engine._command_audio_buffer.extend(speech_chunk)

    text = engine._transcribe_command_buffer()
    assert text == "play believer"
    assert mock_whisper.transcribe.call_count == 2
    # Verify second call enforced language='en'
    _, kwargs = mock_whisper.transcribe.call_args_list[1]
    assert kwargs.get("language") == "en"


def test_voice_engine_counts_zero_pcm_chunks_and_rebinds_stream():
    engine = VoiceEngine(model_path="/nonexistent/model")
    engine._wake_recognizer = MagicMock()

    zero_chunk = b"\x00\x00" * 1600
    for _ in range(16):
        engine.process_audio_chunk(zero_chunk)
    assert engine._silent_zero_chunks == 16

    fake_sounddevice = MagicMock()
    with patch.dict(sys.modules, {"sounddevice": fake_sounddevice}):
        rebound = engine._reopen_audio_stream()
        assert rebound is True
        assert engine._silent_zero_chunks == 0
        fake_sounddevice.RawInputStream.assert_called_once()



def test_private_speech_uses_local_engine_even_with_neural_enabled(tmp_path):
    tts = TTSFeedback(voice="en-US-AriaNeural", cache_dir=str(tmp_path), tts_binary="/usr/bin/espeak-ng")
    with patch.object(tts, "_speak_neural") as cloud, patch.object(tts, "_speak_espeak") as local:
        assert tts.speak("Copied text", non_blocking=False, local_only=True)
        cloud.assert_not_called()
        local.assert_called_once_with("Copied text")
    assert not list(tmp_path.iterdir())


def test_voice_engine_rebinds_when_default_input_source_changes():
    engine = VoiceEngine(model_path="/nonexistent/model")
    engine._active_input_source = "alsa_input.pci"
    fake_sounddevice = MagicMock()

    with patch.dict(sys.modules, {"sounddevice": fake_sounddevice}), \
         patch.object(engine, "_get_default_input_source", side_effect=["alsa_input.pci", "bluez_input.123", "bluez_input.123"]):
        assert engine._check_input_source_change() is False
        fake_sounddevice.RawInputStream.assert_not_called()

        assert engine._check_input_source_change() is True
        fake_sounddevice.RawInputStream.assert_called_once()
        assert engine._active_input_source == "bluez_input.123"


def test_default_model_and_chime_paths_point_to_repo_root():
    import os
    from src.voice.voice_engine import DEFAULT_MODEL_PATH

    assert os.path.isdir(DEFAULT_MODEL_PATH), f"Missing Vosk model dir: {DEFAULT_MODEL_PATH}"
    engine = VoiceEngine(model_path="/nonexistent/model")
    assert os.path.isfile(engine.chime_path), f"Missing wake chime: {engine.chime_path}"


def test_neural_female_voice_falls_back_to_female_espeak():
    tts = TTSFeedback(voice="en-US-AriaNeural", speed=160, pitch=55, tts_binary="/usr/bin/espeak-ng", use_neural=True)
    tts._player_binary = None
    with patch("subprocess.Popen") as mock_popen:
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_popen.return_value = mock_proc

        assert tts.speak("Local female check", non_blocking=False, local_only=True) is True
        mock_popen.assert_called_once_with(
            ["/usr/bin/espeak-ng", "-v", "en-us+f3", "-s", "160", "-p", "55", "--stdin"],
            stdin=-1,
            stdout=-3,
            stderr=-3,
        )


def test_tts_defaults_to_offline_espeak():
    tts = TTSFeedback(tts_binary="/usr/bin/espeak-ng", piper_model_path="")
    assert tts.use_neural is False
    assert tts.voice == "en-us+f3"
    with patch.object(tts, "_speak_neural") as cloud, patch.object(tts, "_speak_espeak", return_value=True) as local:
        assert tts.speak("Offline default", non_blocking=False) is True
        cloud.assert_not_called()
        local.assert_called_once_with("Offline default")


def test_tts_prefers_offline_piper_when_model_present(tmp_path):
    model = tmp_path / "en_US-amy-medium.onnx"
    model.write_bytes(b"fake-onnx")
    tts = TTSFeedback(tts_binary="/usr/bin/espeak-ng", piper_model_path=str(model))
    tts._player_binary = "/usr/bin/mpv"
    with patch.object(tts, "_speak_neural") as cloud, \
         patch.object(tts, "_speak_piper", return_value=True) as piper, \
         patch.object(tts, "_speak_espeak") as espeak:
        assert tts.speak("Hello from Piper", non_blocking=False) is True
        cloud.assert_not_called()
        piper.assert_called_once_with("Hello from Piper")
        espeak.assert_not_called()


def test_tts_invokes_on_speech_finished_callback(tmp_path):
    tts = TTSFeedback(tts_binary="/usr/bin/espeak-ng", piper_model_path="")
    done = []
    tts.set_on_speech_finished(lambda: done.append(True))
    with patch.object(tts, "_speak_espeak", return_value=True):
        assert tts.speak("Done speaking", non_blocking=False) is True
    assert done == [True]
