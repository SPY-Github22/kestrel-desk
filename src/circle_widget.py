"""Compact circular Alexa lockscreen overlay widget.

Renders an antialiased, glowing Alexa emblem at the top of the screen with
animated state pulses (Idle, Listening, Processing, Responding) and playback badges.
"""

from __future__ import annotations

import math
from enum import Enum, auto
from typing import Optional

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PyQt6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget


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
            glow_color = QColor(138, 43, 226, int(180 + 75 * pulse_factor))
            ring_color = QColor(180, 100, 255)
            emblem_color = QColor(210, 150, 255)
            ring_width = 4.0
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
    status_text_signal = pyqtSignal(str, int)

    def __init__(self, diameter: int = 50, auto_hide_idle: bool = False) -> None:
        super().__init__()
        self.auto_hide_idle = auto_hide_idle

        self.setObjectName("MiniAlexaOverlay")
        self.setWindowTitle("MiniAlexaOverlay")

        # Frameless, translucent, stays-on-top tool window (fully Wayland & X11 compliant)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        # Components
        self.circle = GlowingCircle(self, diameter=diameter)

        self.label = QLabel("", self)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setWordWrap(True)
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
        layout.setContentsMargins(0, 4, 0, 4)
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

        self.center_on_screen()

    def center_on_screen(self) -> None:
        """Position the widget pinned neatly at the top-center of the screen."""
        self.setFixedSize(260, 95)
        screen = QApplication.primaryScreen()
        if screen:
            screen_geom = screen.geometry()
            x = (screen_geom.width() - 260) // 2
            y = 40
            self.move(x, y)
        self._ensure_kwin_wayland_rule()

    def _ensure_kwin_wayland_rule(self) -> None:
        """Ensure KWin has a window rule to keep MiniAlexaOverlay pinned to top-center on Wayland."""
        try:
            import shutil
            import subprocess
            if not shutil.which("kwriteconfig6"):
                return
            screen = QApplication.primaryScreen()
            x = 830
            y = 40
            if screen:
                geom = screen.geometry()
                x = (geom.width() - 260) // 2
                y = 40

            # Configure KWin rule so Wayland places overlay at top-center and stays above
            subprocess.run(["kwriteconfig6", "--file", "kwinrulesrc", "--group", "General", "--key", "rules", "1"], check=False)
            subprocess.run(["kwriteconfig6", "--file", "kwinrulesrc", "--group", "1", "--key", "Description", "Mini Alexa Overlay"], check=False)
            subprocess.run(["kwriteconfig6", "--file", "kwinrulesrc", "--group", "1", "--key", "title", "MiniAlexaOverlay"], check=False)
            subprocess.run(["kwriteconfig6", "--file", "kwinrulesrc", "--group", "1", "--key", "titlematch", "1"], check=False)
            subprocess.run(["kwriteconfig6", "--file", "kwinrulesrc", "--group", "1", "--key", "position", f"{x},{y}"], check=False)
            subprocess.run(["kwriteconfig6", "--file", "kwinrulesrc", "--group", "1", "--key", "positionrule", "2"], check=False)
            subprocess.run(["kwriteconfig6", "--file", "kwinrulesrc", "--group", "1", "--key", "above", "true", "--type", "bool"], check=False)
            subprocess.run(["kwriteconfig6", "--file", "kwinrulesrc", "--group", "1", "--key", "aboverule", "2"], check=False)
            subprocess.run(["kwriteconfig6", "--file", "kwinrulesrc", "--group", "1", "--key", "noborder", "true", "--type", "bool"], check=False)
            subprocess.run(["kwriteconfig6", "--file", "kwinrulesrc", "--group", "1", "--key", "noborderrule", "2"], check=False)
            subprocess.run(["kwriteconfig6", "--file", "kwinrulesrc", "--group", "1", "--key", "skiptaskbar", "true", "--type", "bool"], check=False)
            subprocess.run(["kwriteconfig6", "--file", "kwinrulesrc", "--group", "1", "--key", "skiptaskbarrule", "2"], check=False)
            subprocess.run(["kwriteconfig6", "--file", "kwinrulesrc", "--group", "1", "--key", "skippager", "true", "--type", "bool"], check=False)
            subprocess.run(["kwriteconfig6", "--file", "kwinrulesrc", "--group", "1", "--key", "skippagerrule", "2"], check=False)
            subprocess.run(["kwriteconfig6", "--file", "kwinrulesrc", "--group", "1", "--key", "skipswitcher", "true", "--type", "bool"], check=False)
            subprocess.run(["kwriteconfig6", "--file", "kwinrulesrc", "--group", "1", "--key", "skipswitcherrule", "2"], check=False)
            subprocess.run(["qdbus", "org.kde.KWin", "/KWin", "reconfigure"], check=False)
        except Exception:
            pass

    @pyqtSlot(object)
    def _handle_state_changed(self, state: CircleState) -> None:
        """Slot to safely update circle state from any thread."""
        self.circle.set_state(state)
        if self.auto_hide_idle:
            if state == CircleState.IDLE and not self.label.isVisible():
                self.hide()
            else:
                self.show()

    @pyqtSlot(str, int)
    def _handle_status_text(self, text: str, duration_ms: int) -> None:
        """Slot to safely display status text for a given duration in ms."""
        if not text:
            self._clear_status_text()
            return

        self.label.setText(text)
        self.label.show()
        if self.auto_hide_idle:
            self.show()

        if duration_ms > 0:
            self._text_timer.start(duration_ms)

    def _clear_status_text(self) -> None:
        """Hide status text and return circle to IDLE."""
        self.label.hide()
        self.circle.set_state(CircleState.IDLE)
        if self.auto_hide_idle:
            self.hide()

    def update_state(self, state: CircleState) -> None:
        """Thread-safe method to update the glowing ring state."""
        self.state_changed_signal.emit(state)

    def show_status(self, text: str, state: CircleState = CircleState.RESPONDING, duration_sec: float = 4.0) -> None:
        """Thread-safe method to show a status message with a given state."""
        self.update_state(state)
        self.status_text_signal.emit(text, int(duration_sec * 1000))
