"""Compact circular Alexa lockscreen overlay widget.

Renders an antialiased, glowing Alexa emblem at the top of the screen with
animated state pulses (Idle, Listening, Processing, Responding) and playback badges.
"""

from __future__ import annotations

import math
import sys
import threading
from enum import Enum, auto
from typing import Optional

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
    QTextLayout,
    QTextOption,
)
from PyQt6.QtWidgets import QApplication, QLabel, QSizePolicy, QVBoxLayout, QWidget


class CircleState(Enum):
    """Visual animation and glowing states for the circular ring."""

    IDLE = auto()
    LISTENING = auto()
    PROCESSING = auto()
    RESPONDING = auto()


class GlowingCircle(QWidget):
    """A compact glowing circular Alexa emblem with animated pulses and light sweeps."""

    def __init__(self, parent: Optional[QWidget] = None, diameter: int = 50) -> None:
        super().__init__(parent)
        self.diameter = diameter
        self.state = CircleState.IDLE
        self.pulse_phase = 0.0
        self.angle_offset = 0.0

        self.padding = 16
        self.setFixedSize(self.diameter + self.padding, self.diameter + self.padding)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        # 60 FPS animation timer for smooth glow and rotation
        self.anim_timer = QTimer(self)
        self.anim_timer.timeout.connect(self._on_animation_tick)
        self.anim_timer.start(16)

    def set_state(self, state: CircleState) -> None:
        """Switch the glowing ring's visual state."""
        self.state = state
        self.update()

    def _on_animation_tick(self) -> None:
        """Advance pulse and rotation counters."""
        self.pulse_phase += 0.05
        if self.pulse_phase > 2 * math.pi:
            self.pulse_phase -= 2 * math.pi

        if self.state in (CircleState.LISTENING, CircleState.PROCESSING):
            self.angle_offset = (self.angle_offset + 3.0) % 360.0
        elif self.state == CircleState.IDLE:
            self.angle_offset = (self.angle_offset + 0.5) % 360.0

        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        """Draw the compact glowing ring, inner disc, and the authentic Alexa speech-bubble emblem."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        center_x = self.width() / 2.0
        center_y = self.height() / 2.0
        radius = self.diameter / 2.0

        pulse_factor = 0.5 + 0.5 * math.sin(self.pulse_phase)

        # Color palette based on state
        if self.state == CircleState.LISTENING:
            glow_color = QColor(0, 212, 255, int(180 + 75 * pulse_factor))
            ring_color = QColor(0, 190, 255)
            emblem_color = QColor(0, 235, 255)
            ring_width = 3.5
        elif self.state == CircleState.PROCESSING:
            glow_color = QColor(0, 212, 255, int(180 + 75 * pulse_factor))
            ring_color = QColor(0, 190, 255)
            emblem_color = QColor(0, 235, 255)
            ring_width = 3.5
        elif self.state == CircleState.RESPONDING:
            glow_color = QColor(0, 255, 170, int(200 + 55 * pulse_factor))
            ring_color = QColor(0, 230, 140)
            emblem_color = QColor(0, 255, 180)
            ring_width = 3.5
        else:
            # IDLE: Ambient dark azure
            glow_color = QColor(0, 140, 255, 60)
            ring_color = QColor(0, 160, 240, 160)
            emblem_color = QColor(0, 210, 255, 220)
            ring_width = 2.5

        # 1. Soft outer glow halo
        glow_radius = radius + 6.0
        radial = QRadialGradient(center_x, center_y, glow_radius)
        radial.setColorAt(0.65, glow_color)
        radial.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.setBrush(QBrush(radial))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(
            int(center_x - glow_radius),
            int(center_y - glow_radius),
            int(glow_radius * 2),
            int(glow_radius * 2),
        )

        # 2. Dark inner disc
        inner_rect = QRectF(center_x - radius, center_y - radius, radius * 2, radius * 2)
        disc_gradient = QRadialGradient(center_x, center_y, radius)
        disc_gradient.setColorAt(0.0, QColor(15, 20, 32, 245))
        disc_gradient.setColorAt(1.0, QColor(8, 10, 18, 255))
        painter.setBrush(QBrush(disc_gradient))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(inner_rect)

        # 3. Outer glowing Alexa ring
        pen = QPen(ring_color, ring_width)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        ring_margin = ring_width / 2.0
        ring_rect = QRectF(
            center_x - radius + ring_margin,
            center_y - radius + ring_margin,
            (radius - ring_margin) * 2,
            (radius - ring_margin) * 2,
        )

        if self.state in (CircleState.LISTENING, CircleState.PROCESSING):
            # Rotating arc light sweep
            start_angle = int(self.angle_offset * 16)
            span_angle = int(240 * 16)
            painter.drawArc(ring_rect, start_angle, span_angle)
        else:
            painter.drawEllipse(ring_rect)

        # 4. Render Authentic Alexa Speech-Bubble Icon
        # Smooth circular speech bubble with rounded wedge notch at bottom-right (~4:30)
        emblem_scale = (radius * 0.52) / 40.0
        painter.save()
        painter.translate(center_x, center_y)
        painter.scale(emblem_scale, emblem_scale)

        path = QPainterPath()
        # Draw outer contour of Alexa speech bubble centered around (0, 0)
        # Main circle with notch at 45 degrees below horizontal
        path.moveTo(0, -32)
        path.cubicTo(17.67, -32, 32, -17.67, 32, 0)
        path.cubicTo(32, 10.5, 26.9, 19.8, 19.0, 25.5)
        path.lineTo(26.0, 32.5)  # Speech bubble tip
        path.lineTo(17.0, 29.5)  # Return to bubble contour
        path.cubicTo(12.2, 31.2, 6.3, 32, 0, 32)
        path.cubicTo(-17.67, 32, -32, 17.67, -32, 0)
        path.cubicTo(-32, -17.67, -17.67, -32, 0, -32)
        path.closeSubpath()

        # Inner cutout circle
        inner_path = QPainterPath()
        inner_path.addEllipse(QPointF(0, 0), 18, 18)
        alexa_emblem = path.subtracted(inner_path)

        painter.setBrush(QBrush(emblem_color))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPath(alexa_emblem)
        painter.restore()


class AlexaLockscreenWidget(QWidget):
    """Top-anchored transparent lockscreen overlay widget."""

    state_changed_signal = pyqtSignal(object)
    status_text_signal = pyqtSignal(str, object, int)
    lock_state_signal = pyqtSignal(bool)

    def __init__(self, diameter: int = 50, auto_hide_idle: bool = False) -> None:
        super().__init__()
        self.auto_hide_idle = auto_hide_idle
        self._interaction_state = CircleState.IDLE
        self._pointer_active = False
        self._status_text = ""
        self._screen = None
        self._kwin_lock = threading.Lock()
        self._kwin_position = None
        self._kwin_worker = None

        self.setObjectName("MiniAlexaOverlay")
        self.setWindowTitle("MiniAlexaOverlay")

        # Frameless, translucent, stays-on-top tool window (fully Wayland & X11 compliant)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._apply_windows_no_activate()

        # Components
        self.circle = GlowingCircle(self, diameter=diameter)

        self.label = QLabel("", self)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setWordWrap(True)
        self.label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setStyleSheet(
            """
            QLabel {
                color: #FFFFFF;
                font-family: 'Inter', 'Noto Sans', sans-serif;
                font-size: 11px;
                font-weight: 600;
                background-color: rgba(10, 14, 24, 230);
                border: 1px solid rgba(0, 212, 255, 140);
                border-radius: 9px;
                padding: 4px 12px;
            }
            """
        )
        self.label.hide()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 3, 0, 3)
        layout.setSpacing(4)
        layout.addWidget(self.circle, alignment=Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self.label, alignment=Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)

        # Text auto-reset timer
        self._text_timer = QTimer(self)
        self._text_timer.setSingleShot(True)
        self._text_timer.timeout.connect(self._clear_status_text)

        # Thread-safe signal connections
        self.state_changed_signal.connect(self._handle_state_changed)
        self.status_text_signal.connect(self._handle_status_text)
        self.lock_state_signal.connect(self._handle_lock_state)
        QApplication.instance().primaryScreenChanged.connect(self.center_on_screen)

        self.center_on_screen()
        self._refresh_visibility()

    def _apply_windows_no_activate(self) -> None:
        """Ensure Windows never gives keyboard focus or hit-testing to the overlay."""
        if sys.platform != "win32":
            return
        try:
            import ctypes

            hwnd = int(self.winId())
            style = ctypes.windll.user32.GetWindowLongW(hwnd, -20)
            ctypes.windll.user32.SetWindowLongW(hwnd, -20, style | 0x00000020 | 0x00000080 | 0x08000000)
        except Exception:
            pass

    def center_on_screen(self, *_args) -> None:
        """Track the primary screen and its geometry."""
        screen = QApplication.primaryScreen()
        if screen is not self._screen:
            if self._screen is not None:
                try:
                    self._screen.geometryChanged.disconnect(self._resize_and_recenter)
                except (TypeError, RuntimeError):
                    pass
            self._screen = screen
            if screen is not None:
                screen.geometryChanged.connect(self._resize_and_recenter)
        self._resize_and_recenter()

    def _resize_and_recenter(self, *_args) -> None:
        screen = self._screen
        screen_width = screen.geometry().width() if screen else 640
        compact_width = min(screen_width, max(260, self.circle.width()))
        base_height = self.circle.height() + 6
        width, height = compact_width, max(72, base_height)
        if self._status_text:
            self.label.ensurePolished()
            metrics = QFontMetrics(self.label.font())
            # Account for the label's horizontal padding, border, and rounding.
            padding = 28
            max_width = min(540, screen_width, max(320, screen_width - 80))
            min_width = min(220, max_width)
            widest = max((metrics.horizontalAdvance(line) for line in self._status_text.splitlines()), default=0)
            label_width = min(max_width, max(min_width, widest + padding))
            max_lines = min(5, max(1, (260 - base_height - 18) // max(1, metrics.lineSpacing())))
            self.label.setFixedWidth(label_width)
            self.label.setText(self._wrapped_status(self._status_text, max(1, label_width - padding), max_lines))
            width = min(screen_width, max(compact_width, label_width + 20))
            height = min(260, max(95, base_height + self.layout().spacing() + self.label.heightForWidth(label_width)))
        self.setFixedSize(width, height)
        if screen:
            geom = screen.geometry()
            x = geom.x() + (geom.width() - self.width()) // 2
            y = geom.y() + 40
            if self.x() != x or self.y() != y:
                self.move(x, y)
            if QApplication.platformName().startswith("wayland"):
                self._queue_kwin_position(x, y)

    def _wrapped_status(self, text: str, width: int, max_lines: int) -> str:
        text = "\u2028".join(text.splitlines())
        encoded = text.encode("utf-16-le")
        layout = QTextLayout(text, self.label.font())
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        lines = []
        layout.beginLayout()
        for index in range(max_lines):
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            start = line.textStart() * 2
            end = start + line.textLength() * 2
            visible = encoded[start:end].decode("utf-16-le").rstrip()
            if index == max_lines - 1 and end < len(encoded):
                visible = QFontMetrics(self.label.font()).elidedText(
                    visible + "\u2026", Qt.TextElideMode.ElideRight, width,
                )
            lines.append(visible)
        layout.endLayout()
        return "\n".join(lines)

    def _queue_kwin_position(self, x: int, y: int) -> None:
        """Keep configuration I/O off the GUI thread and apply the latest position."""
        with self._kwin_lock:
            if self._kwin_position == (x, y):
                return
            self._kwin_position = (x, y)
            if self._kwin_worker is not None:
                return
            self._kwin_worker = threading.Thread(target=self._apply_kwin_position, daemon=True)
            self._kwin_worker.start()

    def _apply_kwin_position(self) -> None:
        while True:
            with self._kwin_lock:
                target = self._kwin_position
            self._ensure_kwin_wayland_rule(*target)
            with self._kwin_lock:
                if self._kwin_position == target:
                    self._kwin_worker = None
                    return

    def _ensure_kwin_wayland_rule(self, x: int, y: int) -> None:
        """Update the named overlay rule while preserving other KWin rules."""
        import shutil
        import subprocess

        read, write = shutil.which("kreadconfig6"), shutil.which("kwriteconfig6")
        if not read or not write:
            return

        def config(tool, group, key, *args):
            return subprocess.run(
                [tool, "--file", "kwinrulesrc", "--group", str(group), "--key", key, *args],
                capture_output=True, text=True, timeout=1.0, check=True,
            ).stdout.strip()

        try:
            group_list_key = "rules"
            order = config(read, "General", group_list_key)
            if not order:
                order = config(read, "General", "Order")
                if order:
                    group_list_key = "Order"
            groups = order.split(",") if order else []
            if not groups:
                count = int(config(read, "General", "count", "--default", "0"))
                groups = [str(i) for i in range(1, count + 1)]
            group = next(
                (name for name in groups if config(read, name, "Description") == "Mini Alexa Overlay"),
                "mini-alexa-overlay",
            )
            settings = {
                "Description": "Mini Alexa Overlay",
                "title": "MiniAlexaOverlay",
                "titlematch": "1",
                "position": f"{x},{y}",
                "positionrule": "2",
                "above": "true",
                "aboverule": "2",
                "skiptaskbar": "true",
                "skiptaskbarrule": "2",
                "skippager": "true",
                "skippagerrule": "2",
                "skipswitcher": "true",
                "skipswitcherrule": "2",
                "acceptfocus": "false",
                "acceptfocusrule": "2",
                "fsplevel": "4",
                "fsplevelrule": "2",
            }
            changed = group not in groups
            for key, value in settings.items():
                if config(read, group, key) != value:
                    config(write, group, key, value)
                    changed = True
            if group not in groups:
                config(write, "General", group_list_key, ",".join([*groups, group]))
            if not changed:
                return
            qdbus = shutil.which("qdbus6") or shutil.which("qdbus")
            if qdbus:
                subprocess.run(
                    [qdbus, "org.kde.KWin", "/KWin", "reconfigure"],
                    capture_output=True, timeout=1.0, check=False,
                )
        except (OSError, subprocess.SubprocessError, ValueError):
            pass

    def _refresh_visibility(self) -> None:
        state = self._interaction_state
        if state == CircleState.IDLE and self._pointer_active:
            state = CircleState.RESPONDING
        self.circle.set_state(state)
        self.setVisible(not self.auto_hide_idle or state != CircleState.IDLE or not self.label.isHidden())

    @pyqtSlot(bool)
    def _handle_lock_state(self, is_locked: bool) -> None:
        self.auto_hide_idle = not is_locked
        self._refresh_visibility()

    @pyqtSlot(object)
    def _handle_state_changed(self, state: CircleState) -> None:
        self._text_timer.stop()
        self._status_text = ""
        self.label.hide()
        self._interaction_state = state
        self._resize_and_recenter()
        self._refresh_visibility()

    @pyqtSlot(str, object, int)
    def _handle_status_text(self, text: str, state: CircleState, duration_ms: int) -> None:
        self._text_timer.stop()
        self._status_text = text if text.strip() else ""
        self.label.setVisible(bool(self._status_text))
        self._interaction_state = state
        self._resize_and_recenter()
        self._refresh_visibility()
        if duration_ms > 0:
            self._text_timer.start(duration_ms)

    def _clear_status_text(self) -> None:
        self._handle_state_changed(CircleState.IDLE)

    @pyqtSlot()
    def start_pointer(self) -> None:
        self._pointer_active = True
        self._refresh_visibility()

    @pyqtSlot()
    def finish_pointer(self) -> None:
        self._pointer_active = False
        self._refresh_visibility()

    def set_locked(self, is_locked: bool) -> None:
        self.lock_state_signal.emit(is_locked)

    def update_state(self, state: CircleState) -> None:
        """Thread-safe method to update the glowing ring state."""
        self.state_changed_signal.emit(state)

    def show_status(self, text: str, state: CircleState = CircleState.RESPONDING, duration_sec: float = 4.0) -> None:
        """Thread-safe method to show a status message with a given state."""
        self.status_text_signal.emit(text, state, int(duration_sec * 1000))
