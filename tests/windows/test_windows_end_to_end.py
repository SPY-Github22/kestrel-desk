import sys
import types
from unittest.mock import MagicMock, patch

from src.core.memory_store import MemoryStore
from src.daemon import MiniAlexaDaemon
from src.voice.voice_engine import TTSFeedback, VoiceEngine
from src.windows.windows_desktop_controller import WindowsDesktopController
from src.windows.windows_media_controller import WindowsMediaController
from src.windows.windows_system_controller import WindowsSystemController
from src.windows.windows_vision import WindowsScreenLocator


def test_windows_wifi_state_distinguishes_connected_and_disconnected():
    runner = MagicMock()
    runner.return_value = MagicMock(returncode=0, stdout="    Name                   : Wi-Fi\n    State                  : disconnected\n")
    ctrl = WindowsSystemController(cmd_runner=runner)
    assert ctrl.get_radio_state("wifi") is False

    runner.return_value = MagicMock(returncode=0, stdout="    Name                   : Wi-Fi\n    State                  : connected\n")
    assert ctrl.get_radio_state("wifi") is True


def test_windows_time_summary_has_no_leading_zeros():
    ctrl = WindowsSystemController()
    summary = ctrl.get_time_summary()
    assert summary.startswith("It's ")
    assert "It's 0" not in summary


def test_windows_volume_mic_and_window_actions_with_fakes():
    fake_vol = MagicMock()
    fake_vol.GetMasterVolumeLevelScalar.return_value = 0.40
    fake_vol.GetMute.return_value = 0

    fake_pycaw = types.ModuleType("pycaw.pycaw")
    fake_dev = MagicMock()
    fake_dev.Activate.return_value.QueryInterface.return_value = fake_vol
    fake_pycaw.AudioUtilities = MagicMock(GetSpeakers=lambda: fake_dev, GetMicrophone=lambda: fake_dev)
    fake_pycaw.IAudioEndpointVolume = MagicMock(_iid_="iid")
    fake_comtypes = types.ModuleType("comtypes")
    fake_comtypes.CLSCTX_ALL = 1

    fake_win32gui = types.ModuleType("win32gui")
    fake_win32gui.GetForegroundWindow = lambda: 101
    fake_win32gui.ShowWindow = MagicMock()
    fake_win32gui.SetForegroundWindow = MagicMock()
    fake_win32gui.PostMessage = MagicMock()
    fake_win32gui.MoveWindow = MagicMock()
    fake_win32con = types.ModuleType("win32con")
    fake_win32con.SW_RESTORE = 9
    fake_win32con.SW_MINIMIZE = 6
    fake_win32con.SW_MAXIMIZE = 3
    fake_win32con.WM_CLOSE = 16
    fake_win32con.MONITOR_DEFAULTTONEAREST = 2
    fake_win32api = types.ModuleType("win32api")
    fake_win32api.MonitorFromWindow = lambda hwnd, flags: 1
    fake_win32api.GetMonitorInfo = lambda mon: {"Work": (0, 0, 1920, 1040)}

    with patch.dict(sys.modules, {
        "comtypes": fake_comtypes,
        "pycaw": types.ModuleType("pycaw"),
        "pycaw.pycaw": fake_pycaw,
        "win32gui": fake_win32gui,
        "win32con": fake_win32con,
        "win32api": fake_win32api,
    }):
        ctrl = WindowsSystemController()
        ok_v, msg_v = ctrl.adjust_volume("set", 75)
        assert ok_v is True and "75 percent" in msg_v
        fake_vol.SetMasterVolumeLevelScalar.assert_called_with(0.75, None)

        ok_m, msg_m = ctrl.adjust_microphone("mute")
        assert ok_m is True and "muted" in msg_m.lower()

        ok_s, msg_s = ctrl.window_action("snap_left")
        assert ok_s is True and "left" in msg_s
        fake_win32gui.MoveWindow.assert_called_once_with(101, 0, 0, 960, 1040, True)


def test_windows_voice_engine_winsound_and_input_device_detection():
    fake_winsound = types.ModuleType("winsound")
    fake_winsound.SND_FILENAME = 1
    fake_winsound.PlaySound = MagicMock()
    fake_sd = MagicMock()
    fake_sd.query_devices.return_value = {"name": "Headset Microphone (USB)"}

    with patch.object(sys, "platform", "win32"), \
         patch("shutil.which", return_value=None), \
         patch.dict(sys.modules, {"winsound": fake_winsound, "sounddevice": fake_sd}):
        tts = TTSFeedback(cache_dir="/tmp")
        assert tts._play_audio_file("/tmp/test.wav", 5.0) is True
        fake_winsound.PlaySound.assert_called_once_with("/tmp/test.wav", 1)

        engine = VoiceEngine(model_path="/nonexistent/model")
        assert engine._get_default_input_source() == "Headset Microphone (USB)"


def test_daemon_runs_windows_backends_end_to_end():
    runner = MagicMock(return_value=MagicMock(returncode=0, stdout="    All User Profile     : HomeNet\n"))
    sys_ctrl = WindowsSystemController(cmd_runner=runner)
    desk_ctrl = WindowsDesktopController()
    loc = WindowsScreenLocator(window_lister=lambda: [], uia_collector=lambda _h: [])
    media = WindowsMediaController(system_controller=sys_ctrl)

    daemon = MiniAlexaDaemon(
        spotify_controller=media,
        desktop_controller=desk_ctrl,
        screen_locator=loc,
        system_controller=sys_ctrl,
        memory_store=MemoryStore(db_path=":memory:"),
        tts=MagicMock(),
        widget=MagicMock(),
        model_path="/nonexistent/model",
        enable_tts=False,
    )
    res_time = daemon.execute_terminal_command("what time is it")
    assert res_time["ok"] is True
    assert res_time["intent"] == "SYSTEM_TIME"

    res_power = daemon.execute_terminal_command("set power profile to balanced")
    assert res_power["ok"] is True
    assert "balanced" in res_power["message"]
