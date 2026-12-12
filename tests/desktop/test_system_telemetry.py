"""Unit tests for read-only SystemTelemetry & cooldown-gated alerts."""

from src.desktop.system_telemetry import (
    SystemTelemetryMonitor,
    format_system_status_summary,
    read_disk_usage,
    read_memory_mb,
)


def test_read_memory_disk_and_summary(tmp_path):
    fake_mem = tmp_path / "meminfo"
    fake_mem.write_text("MemTotal:       16384000 kB\nMemAvailable:    8192000 kB\n", encoding="utf-8")

    mem = read_memory_mb(str(fake_mem))
    assert mem == (8000, 16000, 50)

    disk = read_disk_usage("/")
    assert disk is not None and 0 <= disk[2] <= 100

    summary = format_system_status_summary(disk_path="/", meminfo_path=str(fake_mem))
    assert "CPU load" in summary
    assert "50 percent" in summary
    assert "disk usage" in summary


def test_telemetry_cooldown_prevents_spam_and_rearms_on_charge():
    now_box = [100.0]
    alerts = []
    bat_state = [(12, 2)]  # 12%, discharging

    mon = SystemTelemetryMonitor(
        on_alert=alerts.append,
        battery_reader=lambda: bat_state[0],
        disk_reader=lambda: (50.0, 200.0, 25),
        alert_cooldown_sec=1800.0,
        battery_low_pct=15,
        disk_high_pct=95,
        clock=lambda: now_box[0],
    )

    # First low-battery check emits alert
    assert mon.check_once() is not None
    assert len(alerts) == 1

    # Within cooldown -> suppressed
    now_box[0] = 500.0
    assert mon.check_once() is None
    assert len(alerts) == 1

    # Plugging in AC re-arms battery alert state cleanly
    bat_state[0] = (14, 1)  # charging
    mon.check_once()
    bat_state[0] = (10, 2)  # unplugged again
    now_box[0] = 600.0
    assert mon.check_once() is not None
    assert len(alerts) == 2
