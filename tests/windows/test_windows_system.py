from unittest.mock import MagicMock

from src.windows.windows_system_controller import WindowsSystemController


def test_windows_system_controller_wifi_and_power_profile():
    runner = MagicMock()
    runner.return_value = MagicMock(returncode=0, stdout="    All User Profile     : HomeOffice\n")
    ctrl = WindowsSystemController(cmd_runner=runner)

    saved = ctrl.list_saved_connections("wifi")
    assert [s.name for s in saved] == ["HomeOffice"]

    ok, msg = ctrl.connect_saved("wifi", "HomeOffice")
    assert ok is True
    assert "HomeOffice" in msg

    ok_p, msg_p = ctrl.set_power_profile("performance")
    assert ok_p is True
    assert "performance" in msg_p


def test_windows_system_controller_brightness_and_chrome_validation():
    runner = MagicMock(return_value=MagicMock(returncode=0, stdout="65\n"))
    popen = MagicMock()
    ctrl = WindowsSystemController(popen_runner=popen, cmd_runner=runner)

    ok_b, msg_b = ctrl.adjust_brightness("up", 15)
    assert ok_b is True
    assert "65 percent" in msg_b

    bad_ok, _ = ctrl.open_in_chrome("javascript:alert(1)")
    assert bad_ok is False
