"""Read-Only System Telemetry & Cooldown-Gated Threshold Alerts for Mini Alexa.

Collects CPU load, RAM usage, and root filesystem capacity via stdlib / `/proc`
in < 2 ms without spawning subprocesses, and emits non-intrusive spoken alerts
for critical battery discharge or disk exhaustion without taking autonomous actions.
"""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from typing import Callable, Dict, Optional, Tuple

logger = logging.getLogger(__name__)


def read_memory_mb(meminfo_path: str = "/proc/meminfo") -> Optional[Tuple[int, int, int]]:
    """Return `(used_mb, total_mb, used_pct)` from `/proc/meminfo`, or None on error."""
    try:
        vals: Dict[str, int] = {}
        with open(meminfo_path, "r", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split(":", 1)
                if len(parts) != 2:
                    continue
                key = parts[0].strip()
                if key in ("MemTotal", "MemAvailable", "MemFree"):
                    num_part = parts[1].strip().split()[0]
                    vals[key] = int(num_part)
        total_kb = vals.get("MemTotal", 0)
        avail_kb = vals.get("MemAvailable", vals.get("MemFree", 0))
        if total_kb <= 0:
            return None
        used_kb = max(0, total_kb - avail_kb)
        pct = max(0, min(100, round((used_kb / total_kb) * 100.0)))
        return used_kb // 1024, total_kb // 1024, pct
    except Exception as exc:
        logger.debug("Failed reading memory info: %s", exc)
        return None


def read_disk_usage(path: str = "/") -> Optional[Tuple[float, float, int]]:
    """Return `(used_gb, total_gb, used_pct)` for filesystem `path`, or None on error."""
    try:
        usage = shutil.disk_usage(path)
        if usage.total <= 0:
            return None
        used_gb = round(usage.used / (1024**3), 1)
        total_gb = round(usage.total / (1024**3), 1)
        pct = max(0, min(100, round((usage.used / usage.total) * 100.0)))
        return used_gb, total_gb, pct
    except Exception as exc:
        logger.debug("Failed reading disk usage for %s: %s", path, exc)
        return None


def read_cpu_load_percent() -> int:
    """Estimate short-term CPU utilization percentage from 1-min load average."""
    try:
        load1 = os.getloadavg()[0]
        cpus = max(1, os.cpu_count() or 1)
        return max(0, min(100, round((load1 / cpus) * 100.0)))
    except Exception:
        return 0


def format_system_status_summary(
    disk_path: str = "/",
    meminfo_path: str = "/proc/meminfo",
) -> str:
    """Build a concise spoken summary of CPU load, RAM, and root disk usage."""
    cpu_pct = read_cpu_load_percent()
    mem = read_memory_mb(meminfo_path)
    disk = read_disk_usage(disk_path)

    parts = [f"CPU load is at {cpu_pct} percent"]
    if mem is not None:
        used_mb, total_mb, mem_pct = mem
        used_gb = round(used_mb / 1024.0, 1)
        total_gb = round(total_mb / 1024.0, 1)
        parts.append(f"memory is {used_gb} of {total_gb} gigabytes ({mem_pct} percent)")
    if disk is not None:
        _, _, disk_pct = disk
        parts.append(f"disk usage is {disk_pct} percent")
    return ", ".join(parts) + "."


class SystemTelemetryMonitor:
    """Slow-polling read-only watcher for critical battery and disk alerts."""

    def __init__(
        self,
        on_alert: Optional[Callable[[str], None]] = None,
        battery_reader: Optional[Callable[[], Optional[Tuple[int, int]]]] = None,
        disk_reader: Optional[Callable[[], Optional[Tuple[float, float, int]]]] = None,
        poll_interval_sec: float = 60.0,
        alert_cooldown_sec: float = 21600.0,
        battery_low_pct: int = 15,
        disk_high_pct: int = 98,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self._on_alert = on_alert
        self._battery_reader = battery_reader
        self._disk_reader = disk_reader or (lambda: read_disk_usage("/"))
        self.poll_interval_sec = max(1.0, float(poll_interval_sec))
        self.alert_cooldown_sec = max(60.0, float(alert_cooldown_sec))
        self.battery_low_pct = int(battery_low_pct)
        self.disk_high_pct = int(disk_high_pct)
        self._clock = clock or time.monotonic

        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_alert_at: Dict[str, float] = {}

    def _emit_once_with_cooldown(self, key: str, message: str, now: float) -> bool:
        prev = self._last_alert_at.get(key)
        if prev is not None and (now - prev) < self.alert_cooldown_sec:
            return False
        self._last_alert_at[key] = now
        if self._on_alert is not None:
            try:
                self._on_alert(message)
            except Exception as exc:
                logger.debug("Telemetry alert callback failed: %s", exc)
        return True

    def check_once(self) -> Optional[str]:
        """Run one non-blocking threshold check; returns emitted alert text if any."""
        now = self._clock()
        emitted: Optional[str] = None

        if self._battery_reader is not None:
            try:
                bat = self._battery_reader()
            except Exception:
                bat = None
            if bat is not None:
                pct, state_code = bat
                # UPower State 2 = Discharging
                if state_code == 2 and pct <= self.battery_low_pct:
                    msg = f"Heads up: battery is critically low at {pct} percent."
                    if self._emit_once_with_cooldown("battery_low", msg, now):
                        emitted = msg
                elif state_code != 2 or pct > self.battery_low_pct + 5:
                    self._last_alert_at.pop("battery_low", None)

        try:
            disk = self._disk_reader()
        except Exception:
            disk = None
        if disk is not None:
            _, _, disk_pct = disk
            if disk_pct >= self.disk_high_pct:
                msg = f"Heads up: root disk usage is high at {disk_pct} percent."
                if self._emit_once_with_cooldown("disk_high", msg, now):
                    emitted = msg

        return emitted

    def start(self) -> None:
        """Start slow background polling thread."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="MiniAlexaTelemetry", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        # Initial settle wait so startup TTS doesn't collide
        if self._stop_event.wait(timeout=min(10.0, self.poll_interval_sec)):
            return
        while not self._stop_event.is_set():
            self.check_once()
            if self._stop_event.wait(timeout=self.poll_interval_sec):
                break

    def stop(self) -> None:
        """Stop polling cleanly."""
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
