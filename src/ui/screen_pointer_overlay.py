"""60 FPS Transparent Click-Through Shaky Pointer Overlay for Mini Alexa.

Draws an animated, electric shaky guidance ray originating from the Alexa
emblem directly to a target screen coordinate, holding for 2.0 seconds with a
pulsing reticle before shaking backwards in retraction back into the Alexa icon.
"""

from __future__ import annotations

import logging
import math
import sys
import time
from enum import Enum, auto
from typing import List, Optional, Tuple

from PyQt6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PyQt6.QtWidgets import QApplication, QWidget

logger = logging.getLogger(__name__)


class AnimationPhase(Enum):
    """Lifecycle phases for the animated screen pointer ray."""

    IDLE = auto()
    EXTENDING = auto()
    HOLDING = auto()
    RETRACTING = auto()
    FINISHED = auto()


def compute_shaky_ray_points(
    origin: Tuple[float, float],
    target: Tuple[float, float],
    progress: float,
    phase_angle: float,
    amplitude: float = 14.0,
    segments: int = 28,
) -> List[QPointF]:
    """Generate displaced polyline points along the active portion of the ray.

    Args:
        origin: Starting point (Alexa icon center) `(x0, y0)`.
        target: Destination click point `(x1, y1)`.
        progress: Fraction of total distance currently extended, in `[0.0, 1.0]`.
        phase_angle: Continuous animation phase in radians driving vibration.
        amplitude: Peak orthogonal jitter in pixels along the body of the ray.
        segments: Number of interpolated segments along the ray.

    Returns:
        List of `QPointF` points from origin to the current ray tip.
    """
    progress = max(0.0, min(1.0, float(progress)))
    if progress <= 0.001 or segments < 2:
        return [QPointF(origin[0], origin[1])]

    x0, y0 = origin
    x1, y1 = target
    dx = x1 - x0
    dy = y1 - y0
    dist = math.hypot(dx, dy)
    if dist < 1.0:
        return [QPointF(x0, y0)]

    # Unit orthogonal vector perpendicular to origin -> target
    nx = -dy / dist
    ny = dx / dist

    tip_x = x0 + dx * progress
    tip_y = y0 + dy * progress
    active_dx = tip_x - x0
    active_dy = tip_y - y0

    # Scale amplitude gracefully for very short distances so tiny rays don't loop wildly
    effective_amp = min(amplitude, max(4.0, dist * progress * 0.12))

    points: List[QPointF] = []
    for i in range(segments + 1):
        u = i / segments  # 0.0 at origin -> 1.0 at current tip
        base_x = x0 + active_dx * u
        base_y = y0 + active_dy * u

        # Envelope keeps origin & tip strictly anchored to icon and target pixel
        envelope = math.sin(math.pi * u)

        # Multi-harmonic wave + rapid jitter creates organic electric tremor
        wave = (
            0.55 * math.sin(u * 14.0 - phase_angle * 1.6)
            + 0.30 * math.sin(u * 29.0 + phase_angle * 2.7)
            + 0.15 * math.cos(u * 47.0 - phase_angle * 4.1)
        )
        offset = envelope * effective_amp * wave
        points.append(QPointF(base_x + nx * offset, base_y + ny * offset))

    return points


class ScreenPointerOverlay(QWidget):
    """Full-screen transparent click-through overlay rendering the shaky Alexa pointer."""

    point_requested = pyqtSignal(int, int, int, int, str, str)
    animation_finished = pyqtSignal()

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        extend_duration_sec: float = 0.32,
        hold_duration_sec: float = 2.0,
        retract_duration_sec: float = 0.35,
    ) -> None:
        super().__init__(parent)
        self.extend_duration = extend_duration_sec
        self.hold_duration = hold_duration_sec
        self.retract_duration = retract_duration_sec

        self.phase = AnimationPhase.IDLE
        self._origin = (960.0, 77.0)
        self._target = (960.0, 400.0)
        self._label = ""
        self._target_window_id = ""
        self._progress = 0.0
        self._wave_phase = 0.0
        self._phase_started_at = 0.0

        self.setObjectName("MiniAlexaPointerOverlay")
        self.setWindowTitle("MiniAlexaPointerOverlay")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if sys.platform == "win32":
            try:
                import ctypes

                hwnd = int(self.winId())
                style = ctypes.windll.user32.GetWindowLongW(hwnd, -20)
                ctypes.windll.user32.SetWindowLongW(hwnd, -20, style | 0x00000020 | 0x00000080 | 0x08000000)
            except Exception:
                pass

        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._on_tick)

        self.point_requested.connect(self._start_animation_slot)

    def point_to(
        self,
        origin: Tuple[int, int],
        target: Tuple[int, int],
        label: str = "",
        target_window_id: str = "",
    ) -> None:
        """Thread-safe entry point to animate a shaky ray from `origin` to `target`."""
        self.point_requested.emit(
            int(origin[0]),
            int(origin[1]),
            int(target[0]),
            int(target[1]),
            str(label),
            str(target_window_id),
        )

    @pyqtSlot(int, int, int, int, str, str)
    def _start_animation_slot(
        self,
        ox: int,
        oy: int,
        tx: int,
        ty: int,
        label: str,
        target_window_id: str = "",
    ) -> None:
        """Initialize overlay geometry and begin the EXTENDING -> HOLDING -> RETRACTING sequence."""
        offset = self._fit_to_screen(QPoint(tx, ty))
        self._origin = (float(ox - offset.x()), float(oy - offset.y()))
        self._target = (float(tx - offset.x()), float(ty - offset.y()))
        self._label = label
        self._target_window_id = target_window_id
        self._progress = 0.0
        self._wave_phase = 0.0
        self.phase = AnimationPhase.EXTENDING
        self._phase_started_at = time.monotonic()

        app = QApplication.instance()
        platform = app.platformName().lower() if app else ""
        if "wayland" in platform:
            self.showFullScreen()
            self._configure_wayland_non_activating(target_window_id)
        else:
            self.show()

        self._anim_timer.start(16)
        self.update()

    def _fit_to_screen(self, target: QPoint) -> QPoint:
        """Cover the target's display and return its global origin."""
        app = QApplication.instance()
        screen = (app.screenAt(target) or app.primaryScreen()) if app else None
        if screen is not None:
            geom = screen.geometry()
            if self.screen() != screen:
                self.setScreen(screen)
            self.setGeometry(geom)
            return geom.topLeft()
        self.setGeometry(0, 0, 1920, 1080)
        return QPoint()

    def _configure_wayland_non_activating(self, target_window_id: str = "") -> None:
        """Keep overlay above panels on Wayland and ensure the intended target window stays in front."""
        try:
            import json
            import os
            import tempfile
            from PyQt6.QtDBus import QDBusConnection, QDBusInterface

            bus = QDBusConnection.sessionBus()
            scripting = QDBusInterface("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", bus)
            if not scripting.isValid():
                return

            target_id_json = json.dumps(target_window_id or "")
            js = f"""
var wins = workspace.windowList();
var overlay = null;
var targetWin = null;
var prevActive = null;
var wantedId = {target_id_json};
for (var i = 0; i < wins.length; i++) {{
    var w = wins[i];
    var cap = String(w.caption || "");
    if (cap === "MiniAlexaPointerOverlay") {{
        overlay = w;
        w.skipTaskbar = true;
        w.skipPager = true;
        w.skipSwitcher = true;
        w.keepAbove = true;
    }} else {{
        if (wantedId !== "" && String(w.internalId || "") === wantedId) {{
            targetWin = w;
        }}
        if (!w.dock && !w.desktopWindow && !w.minimized && cap.indexOf("MiniAlexa") !== 0) {{
            if (!prevActive || w.stackingOrder > prevActive.stackingOrder) {{
                prevActive = w;
            }}
        }}
    }}
}}
if (targetWin) {{
    if (targetWin.minimized) targetWin.minimized = false;
    workspace.activeWindow = targetWin;
}} else if (overlay && overlay.active && prevActive) {{
    workspace.activeWindow = prevActive;
}}
"""
            fd, path = tempfile.mkstemp(prefix="minialexa_overlay_", suffix=".js")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(js)
            try:
                reply = scripting.call("loadScript", path, "minialexa_overlay_layer")
                args = reply.arguments()
                if args:
                    sid = args[0]
                    obj = QDBusInterface("org.kde.KWin", f"/Scripting/Script{sid}", "org.kde.kwin.Script", bus)
                    obj.call("run")
                    obj.call("stop")
            finally:
                try:
                    os.unlink(path)
                except OSError:
                    pass
        except Exception as exc:
            logger.debug("Optional Wayland overlay stacking setup skipped: %s", exc)

    def step_animation(self, now: Optional[float] = None) -> AnimationPhase:
        """Advance animation state machine based on elapsed time (testable deterministically)."""
        ts = time.monotonic() if now is None else now
        elapsed = max(0.0, ts - self._phase_started_at)

        if self.phase == AnimationPhase.EXTENDING:
            ratio = min(1.0, elapsed / max(0.01, self.extend_duration))
            # Smooth ease-out cubic extension
            self._progress = 1.0 - (1.0 - ratio) ** 3
            self._wave_phase += 0.45
            if ratio >= 1.0:
                self.phase = AnimationPhase.HOLDING
                self._progress = 1.0
                self._phase_started_at = ts

        elif self.phase == AnimationPhase.HOLDING:
            self._progress = 1.0
            self._wave_phase += 0.32
            if elapsed >= self.hold_duration:
                self.phase = AnimationPhase.RETRACTING
                self._phase_started_at = ts

        elif self.phase == AnimationPhase.RETRACTING:
            ratio = min(1.0, elapsed / max(0.01, self.retract_duration))
            # Smooth ease-in contraction with brisk reverse tremor
            self._progress = max(0.0, 1.0 - (ratio ** 2))
            self._wave_phase -= 0.55
            if ratio >= 1.0:
                self._progress = 0.0
                self.phase = AnimationPhase.FINISHED
                self._anim_timer.stop()
                self.hide()
                self.animation_finished.emit()

        return self.phase

    def _on_tick(self) -> None:
        """60 FPS timer tick updating shader waves and triggering repaint."""
        self.step_animation()
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        """Render the glowing shaky electric ray, directional arrowhead, and target reticle."""
        if self.phase in (AnimationPhase.IDLE, AnimationPhase.FINISHED):
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Slightly boost jitter during extend/retract motion for dramatic shake
        if self.phase == AnimationPhase.RETRACTING:
            amp = 18.0
        elif self.phase == AnimationPhase.EXTENDING:
            amp = 16.0
        else:
            amp = 10.5

        points = compute_shaky_ray_points(
            origin=self._origin,
            target=self._target,
            progress=self._progress,
            phase_angle=self._wave_phase,
            amplitude=amp,
            segments=30,
        )

        if len(points) >= 2:
            path = QPainterPath(points[0])
            for pt in points[1:]:
                path.lineTo(pt)

            fade = 1.0 if self.phase != AnimationPhase.RETRACTING else max(0.15, self._progress)

            # 1. Outer ambient cyan aura
            pen_outer = QPen(QColor(0, 200, 255, int(65 * fade)), 14.0)
            pen_outer.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen_outer.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen_outer)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)

            # 2. Primary electric neon beam
            pen_mid = QPen(QColor(0, 232, 255, int(195 * fade)), 5.0)
            pen_mid.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen_mid.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen_mid)
            painter.drawPath(path)

            # 3. White-hot center core
            pen_core = QPen(QColor(228, 252, 255, int(245 * fade)), 2.1)
            pen_core.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen_core.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen_core)
            painter.drawPath(path)

            # 4. Crisp glowing tip & arrowhead
            tip = points[-1]
            prev = points[-2]
            self._draw_arrowhead(painter, prev, tip, fade)

        # 5. Pulsating target reticle once ray reaches (or holds near) target
        if self._progress > 0.72:
            reticle_alpha = min(1.0, (self._progress - 0.72) / 0.28)
            self._draw_target_reticle(painter, reticle_alpha)

    @staticmethod
    def _draw_arrowhead(painter: QPainter, prev: QPointF, tip: QPointF, fade: float) -> None:
        angle = math.atan2(tip.y() - prev.y(), tip.x() - prev.x())
        head_len = 13.0
        spread = 0.52

        p1 = QPointF(
            tip.x() - head_len * math.cos(angle - spread),
            tip.y() - head_len * math.sin(angle - spread),
        )
        p2 = QPointF(
            tip.x() - head_len * math.cos(angle + spread),
            tip.y() - head_len * math.sin(angle + spread),
        )

        head_pen = QPen(QColor(0, 240, 255, int(230 * fade)), 3.0)
        head_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(head_pen)
        painter.drawLine(tip, p1)
        painter.drawLine(tip, p2)

    def _draw_target_reticle(self, painter: QPainter, alpha_factor: float) -> None:
        tx, ty = self._target
        pulse = 0.5 + 0.5 * math.sin(self._wave_phase * 0.9)
        radius = 15.0 + 5.0 * pulse

        # Soft radial spotlight centered on the exact target button
        halo = QRadialGradient(tx, ty, radius + 12.0)
        halo.setColorAt(0.0, QColor(0, 245, 255, int(115 * alpha_factor)))
        halo.setColorAt(0.6, QColor(0, 212, 255, int(45 * alpha_factor)))
        halo.setColorAt(1.0, QColor(0, 212, 255, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(halo))
        painter.drawEllipse(QPointF(tx, ty), radius + 12.0, radius + 12.0)

        # Crisp pulsing ring framing the button
        ring_pen = QPen(QColor(0, 245, 255, int(235 * alpha_factor)), 2.4)
        painter.setPen(ring_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(tx, ty), radius, radius)

        # Compact callout pill offset cleanly below-left or inside viewport
        if self._label:
            pill_w = min(220, max(110, len(self._label) * 7 + 22))
            pill_h = 26
            px = min(max(8.0, tx - pill_w * 0.7), float(max(100, self.width() - pill_w - 8)))
            py = ty + radius + 10.0
            if py + pill_h > self.height() - 8:
                py = ty - radius - pill_h - 10.0

            pill_rect = QRectF(px, py, pill_w, pill_h)
            painter.setBrush(QBrush(QColor(10, 16, 28, int(220 * alpha_factor))))
            painter.setPen(QPen(QColor(0, 220, 255, int(185 * alpha_factor)), 1.2))
            painter.drawRoundedRect(pill_rect, 8.0, 8.0)

            painter.setPen(QColor(245, 252, 255, int(245 * alpha_factor)))
            painter.setFont(QFont("Inter", 9, QFont.Weight.DemiBold))
            painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, self._label)
