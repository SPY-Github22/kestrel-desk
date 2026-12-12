"""Unit tests for SystemController desktop app launching, KWin window actions, and D-Bus controls."""

import datetime
import os
from unittest.mock import MagicMock

from src.vision.screen_locator import ScreenLocator, WindowInfo
from src.desktop.system_controller import DesktopAppEntry, SystemController, _clean_desktop_exec, index_desktop_applications


def test_desktop_indexing_and_exec_cleanup(tmp_path):
    app_dir = tmp_path / "apps"
    app_dir.mkdir()

    (app_dir / "org.kde.kcalc.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=KCalc\nGenericName=Calculator\nExec=kcalc %U\n",
        encoding="utf-8",
    )
    (app_dir / "hidden.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Hidden Tool\nNoDisplay=true\nExec=hidden\n",
        encoding="utf-8",
    )

    index = index_desktop_applications([str(app_dir)])
    assert "kcalc" in index
    assert "calculator" in index
    assert "hidden tool" not in index
    assert _clean_desktop_exec("kcalc %U --option \"a b\"") == ["kcalc", "--option", "a b"]

    ctrl = SystemController(app_dirs=[str(app_dir)])
    assert ctrl.resolve_desktop_entry("calculator").desktop_id == "org.kde.kcalc"
    # Fuzzy spelling drift matches KCalc
    assert ctrl.resolve_desktop_entry("kalk").desktop_id == "org.kde.kcalc"


def test_open_app_invokes_non_blocking_popen(tmp_path):
    app_dir = tmp_path / "apps"
    app_dir.mkdir()
    (app_dir / "firefox.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Firefox\nExec=firefox %u\n",
        encoding="utf-8",
    )
    mock_popen = MagicMock()
    ctrl = SystemController(app_dirs=[str(app_dir)], popen_runner=mock_popen)

    ok, msg = ctrl.open_app("firefox")
    assert ok is True
    assert "Opening Firefox" in msg
    mock_popen.assert_called_once()


def test_open_app_rejects_arbitrary_cli_binaries(tmp_path):
    app_dir = tmp_path / "apps"
    app_dir.mkdir()
    # Even if a DE has shutdown/reboot/sharing desktop files, never fuzzy/substring-launch them unsafely
    (app_dir / "lxqt-shutdown.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Shutdown\nExec=lxqt-leave --shutdown\n",
        encoding="utf-8",
    )
    (app_dir / "rquickshare.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=RQuickShare\nGenericName=File Sharing\nExec=rquickshare\n",
        encoding="utf-8",
    )

    mock_popen = MagicMock()
    for d in ([], [str(app_dir)]):
        ctrl = SystemController(app_dirs=d, popen_runner=mock_popen)
        for dangerous in ("rm", "bash", "sh", "python", "poweroff", "reboot", "sudo", "shutdown"):
            ok, msg = ctrl.open_app(dangerous)
            assert ok is False, f"open_app({dangerous!r}) unexpectedly succeeded: {msg}"
            assert "couldn't find an installed app" in msg.lower()

    mock_popen.assert_not_called()


def test_brightness_and_battery_and_time():
    calls = []

    def fake_qdbus(args):
        calls.append(args)
        if args[-1] == "brightness":
            return 0, "4500"
        if args[-1] == "brightnessMax":
            return 0, "10000"
        if args[-2] == "setBrightness":
            return 0, ""
        if "org.freedesktop.UPower.Device" in args[-1]:
            return 0, "Percentage: 82.0\nState: 1"
        if args[-1] == "Lock":
            return 0, ""
        return 1, ""

    ctrl = SystemController(app_dirs=[], qdbus_runner=fake_qdbus)

    assert ctrl.get_brightness_percent() == 45
    ok_b, msg_b = ctrl.adjust_brightness(-15)
    assert ok_b is True
    assert "30 percent" in msg_b
    assert any("setBrightness" in c and "3000" in c for c in calls)

    # Clamped lower bound
    ok_low, msg_low = ctrl.set_brightness_percent(0)
    assert ok_low is True
    assert "5 percent" in msg_low

    ok_bat, msg_bat = ctrl.get_battery_status()
    assert ok_bat is True
    assert "82 percent" in msg_bat
    assert "charging" in msg_bat

    ok_lock, msg_lock = ctrl.lock_screen()
    assert ok_lock is True
    assert "Locking" in msg_lock

    t_str = ctrl.get_time_summary(datetime.datetime(2026, 12, 8, 21, 5))
    assert "9:05 PM" in t_str
    assert "December 8" in t_str


def test_window_action_snap_and_minimize():
    ff = WindowInfo(
        caption="Mozilla Firefox",
        resource_class="firefox",
        resource_name="firefox",
        x=0,
        y=36,
        width=1920,
        height=1044,
        client_x=0,
        client_y=36,
        client_width=1920,
        client_height=1044,
        internal_id="{ff-uuid}",
    )
    executed_js = []
    mock_provider = MagicMock()
    mock_provider.dbus_service = "org.minialexa.Test"
    mock_provider.DBUS_PATH = "/ScreenLocator"
    mock_provider.list_windows.return_value = [ff]

    def fake_run_kwin(js_code):
        executed_js.append(js_code)
        return '{"ok":true}'

    mock_provider._run_kwin_query.side_effect = fake_run_kwin
    locator = ScreenLocator(window_lister=lambda: [ff], window_raiser=lambda w: True)
    ctrl = SystemController(kwin_provider=mock_provider, screen_locator=locator, app_dirs=[])

    ok, msg = ctrl.window_action("snap_left", "firefox")
    assert ok is True
    assert "left half" in msg
    assert "area.x" in executed_js[-1]

    ok_min, msg_min = ctrl.window_action("minimize", "firefox")
    assert ok_min is True
    assert "Minimized Firefox" in msg_min
    assert "w.minimized = true" in executed_js[-1]


def test_wait_for_window_succeeds_on_focus_and_fails_on_missing():
    # Sequence: no window -> unfocused window -> raised active window
    unfocused = WindowInfo(
        caption="Untitled — KWrite",
        resource_class="org.kde.kwrite",
        resource_name="kwrite",
        x=0,
        y=36,
        width=900,
        height=700,
        client_x=0,
        client_y=64,
        client_width=900,
        client_height=672,
        active=False,
        internal_id="{kw-1}",
    )
    focused = WindowInfo(
        caption="Untitled — KWrite",
        resource_class="org.kde.kwrite",
        resource_name="kwrite",
        x=0,
        y=36,
        width=900,
        height=700,
        client_x=0,
        client_y=64,
        client_width=900,
        client_height=672,
        active=True,
        internal_id="{kw-1}",
    )
    snapshots = iter([[], [unfocused], [focused]])
    raiser_calls = []

    locator = ScreenLocator(
        window_lister=lambda: next(snapshots, [focused]),
        window_raiser=lambda w: raiser_calls.append(w.internal_id) or True,
    )
    ctrl = SystemController(app_dirs=[], screen_locator=locator)

    ok, win = ctrl.wait_for_window("notepad", timeout_sec=0.5, poll_interval=0.01)
    assert ok is True
    assert win is not None and win.active is True
    assert raiser_calls == ["{kw-1}"]

    # Missing app times out cleanly
    locator_empty = ScreenLocator(window_lister=lambda: [], window_raiser=lambda _w: False)
    ctrl_empty = SystemController(app_dirs=[], screen_locator=locator_empty)
    ok_miss, win_miss = ctrl_empty.wait_for_window("firefox", timeout_sec=0.03, poll_interval=0.01)
    assert ok_miss is False
    assert win_miss is None


def test_set_power_profile_validation_and_command():
    calls = []

    def fake_qdbus(args):
        calls.append(args)
        return 0, ""

    ctrl = SystemController(app_dirs=[], qdbus_runner=fake_qdbus)
    ok_bad, _ = ctrl.set_power_profile("overclock_9000")
    assert ok_bad is False
    assert calls == []

    from unittest.mock import patch
    with patch("shutil.which", return_value="/usr/bin/powerprofilesctl"):
        ok_p, msg_p = ctrl.set_power_profile("performance")
        assert ok_p is True
        assert "performance" in msg_p
        assert calls[-1] == ["powerprofilesctl", "set", "performance"]

        ok_s, msg_s = ctrl.set_power_profile("battery saver")
        assert ok_s is True
        assert "power-saver" in msg_s
        assert calls[-1] == ["powerprofilesctl", "set", "power-saver"]


def test_open_app_instances_and_split_windows_half():
    t1 = WindowInfo("kitty 1", "kitty", "kitty", 0, 36, 900, 700, 0, 64, 900, 672, internal_id="{t1}")
    t2 = WindowInfo("kitty 2", "kitty", "kitty", 100, 36, 900, 700, 100, 64, 900, 672, internal_id="{t2}")

    executed_js = []
    mock_provider = MagicMock()
    mock_provider.dbus_service = "org.minialexa.Test"
    mock_provider.DBUS_PATH = "/ScreenLocator"
    mock_provider._run_kwin_query.side_effect = lambda js: (executed_js.append(js) or '{"ok":true}')

    mock_popen = MagicMock()
    snapshots = iter([[], [t1, t2]])
    locator = ScreenLocator(window_lister=lambda: next(snapshots, [t1, t2]), window_raiser=lambda _w: True)
    ctrl = SystemController(
        kwin_provider=mock_provider,
        screen_locator=locator,
        app_dirs=[],
        popen_runner=mock_popen,
    )

    ok_open, msg_open, wins = ctrl.open_app_instances("kitty", count=2, stagger_sec=0.0, wait_timeout_sec=0.05)
    assert ok_open is True
    assert "2 kitty" in msg_open.lower()
    assert mock_popen.call_count == 2
    assert len(wins) == 2

    ok_split, msg_split = ctrl.split_windows_half("left", "terminal", window_ids=["{t1}", "{t2}"])
    assert ok_split is True
    assert "50/50" in msg_split
    assert len(executed_js) == 2
    assert "y: area.y" in executed_js[0]
    assert "y: area.y + Math.floor(area.height / 2)" in executed_js[1]
