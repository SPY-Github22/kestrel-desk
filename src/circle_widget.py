"""Circular Alexa-style lockscreen overlay widget.

Renders an antialiased, glowing circular ring with animated state pulses
(Idle, Listening, Processing, Responding) and displays live playback status.
"""

from __future__ import annotations

import math
from enum import Enum, auto
from typing import Optional

from PyQt6.QtCore import QPoint, QRectF, QSize, Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QLinearGradient,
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
    """A glowing, pulsing circular ring mimicking the Alexa light ring."""

    def __init__(self, parent: Optional[QWidget] = None, diameter: int = 140) -> None:
        super().__init__(parent)
        self.diameter = diameter
        self.state = CircleState.IDLE
        self.pulse_phase = 0.0
        self.angle_offset = 0.0

        self.setFixedSize(self.diameter + 40, self.diameter + 40)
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
        """Draw the antialiased glowing ring and inner disc."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        center_x = self.width() / 2.0
        center_y = self.height() / 2.0
        radius = self.diameter / 2.0

        # Determine color palette based on active state
        pulse_factor = 0.5 + 0.5 * math.sin(self.pulse_phase)
        if self.state == CircleState.LISTENING:
            # Electric cyan / Alexa blue
            glow_color = QColor(0, 212, 255, int(180 + 75 * pulse_factor))
            ring_color = QColor(0, 170, 255)
            ring_width = 8.0
        elif self.state == CircleState.PROCESSING:
            # Deep purple / vibrant blue pulsing
            glow_color = QColor(138, 43, 226, int(180 + 75 * pulse_factor))
            ring_color = QColor(180, 100, 255)
            ring_width = 9.0
        elif self.state == CircleState.RESPONDING:
            # Vibrant emerald green / teal confirmation
            glow_color = QColor(0, 255, 170, int(200 + 55 * pulse_factor))
            ring_color = QColor(0, 230, 140)
            ring_width = 8.0
        else:
            # IDLE: Subtle ambient dark azure
            glow_color = QColor(0, 100, 200, 60)
            ring_color = QColor(0, 140, 220, 140)
            ring_width = 5.0

        # 1. Draw outer soft glow halo
        glow_radius = radius + 14.0
        radial = QRadialGradient(center_x, center_y, glow_radius)
        radial.setColorAt(0.7, glow_color)
        radial.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.setBrush(QBrush(radial))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(
            int(center_x - glow_radius),
            int(center_y - glow_radius),
            int(glow_radius * 2),
            int(glow_radius * 2),
        )

        # 2. Draw dark inner disc
        inner_rect = QRectF(center_x - radius, center_y - radius, radius * 2, radius * 2)
        disc_gradient = QRadialGradient(center_x, center_y, radius)
        disc_gradient.setColorAt(0.0, QColor(18, 22, 34, 235))
        disc_gradient.setColorAt(1.0, QColor(10, 12, 20, 245))
        painter.setBrush(QBrush(disc_gradient))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(inner_rect)

        # 3. Draw high-intensity glowing boundary ring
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


class AlexaLockscreenWidget(QWidget):
    """Always-on-top transparent lockscreen overlay with glowing Alexa ring and text."""

    state_changed_signal = pyqtSignal(object)
    status_text_signal = pyqtSignal(str, int)

    def __init__(self, diameter: int = 130, auto_hide_idle: bool = False) -> None:
        super().__init__()
        self.auto_hide_idle = auto_hide_idle

        # Setup frameless, translucent, always-on-top window flags
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.BypassWindowManagerHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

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
                font-size: 13px;
                font-weight: 600;
                background-color: rgba(15, 20, 30, 210);
                border: 1px solid rgba(0, 212, 255, 120);
                border-radius: 12px;
                padding: 6px 14px;
            }
            """
        )
        self.label.hide()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        layout.addWidget(self.circle, alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.label, alignment=Qt.AlignmentFlag.AlignCenter)

        # Text auto-reset timer
        self._text_timer = QTimer(self)
        self._text_timer.setSingleShot(True)
        self._text_timer.timeout.connect(self._clear_status_text)

        # Thread-safe signal connections
        self.state_changed_signal.connect(self._handle_state_changed)
        self.status_text_signal.connect(self._handle_status_text)

        self.center_on_screen()

    def center_on_screen(self) -> None:
        """Position the widget near the bottom center of the active display."""
        screen = QApplication.primaryScreen()
        if screen:
            screen_geom = screen.geometry()
            self.adjustSize()
            x = int(screen_geom.x() + (screen_geom.width() - self.width()) / 2)
            y = int(screen_geom.y() + screen_geom.height() - self.height() - 80)
            self.move(x, y)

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
        self.adjustSize()
        self.center_on_screen()
        if self.auto_hide_idle:
            self.show()

        if duration_ms > 0:
            self._text_timer.start(duration_ms)

    def _clear_status_text(self) -> None:
        """Hide status text and return circle to IDLE."""
        self.label.hide()
        self.circle.set_state(CircleState.IDLE)
        self.adjustSize()
        self.center_on_screen()
        if self.auto_hide_idle:
            self.hide()

    def update_state(self, state: CircleState) -> None:
        """Thread-safe method to update the glowing ring state."""
        self.state_changed_signal.emit(state)

    def show_status(self, text: str, state: CircleState = CircleState.RESPONDING, duration_sec: float = 4.0) -> None:
        """Thread-safe method to show a status message with a given state."""
        self.update_state(state)
        self.status_text_signal.emit(text, int(duration_sec * 1000))
