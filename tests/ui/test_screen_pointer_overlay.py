"""Unit tests for ScreenPointerOverlay shaky ray math and animation lifecycle."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from src.ui.screen_pointer_overlay import (
    AnimationPhase,
    ScreenPointerOverlay,
    compute_shaky_ray_points,
)


def _ensure_qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication(["pytest", "-platform", "offscreen"])
    return app


def test_compute_shaky_ray_points_anchors_and_progress():
    origin = (960.0, 77.0)
    target = (1400.0, 500.0)

    # Progress 0 returns origin point only
    pts_zero = compute_shaky_ray_points(origin, target, progress=0.0, phase_angle=1.2)
    assert len(pts_zero) == 1
    assert pts_zero[0].x() == origin[0]
    assert pts_zero[0].y() == origin[1]

    # Progress 1.0 anchors exact origin at start and exact target at end while middle shakes
    pts_full = compute_shaky_ray_points(origin, target, progress=1.0, phase_angle=0.8, amplitude=14.0, segments=20)
    assert len(pts_full) == 21
    assert abs(pts_full[0].x() - origin[0]) < 1e-6
    assert abs(pts_full[0].y() - origin[1]) < 1e-6
    assert abs(pts_full[-1].x() - target[0]) < 1e-4
    assert abs(pts_full[-1].y() - target[1]) < 1e-4

    # Interior points deviate orthogonally from straight chord
    mid = pts_full[10]
    chord_mid_x = (origin[0] + target[0]) / 2.0
    chord_mid_y = (origin[1] + target[1]) / 2.0
    deviation = ((mid.x() - chord_mid_x) ** 2 + (mid.y() - chord_mid_y) ** 2) ** 0.5
    assert deviation > 0.1


def test_overlay_flags_and_animation_phases():
    app = _ensure_qapp()
    overlay = ScreenPointerOverlay(
        extend_duration_sec=0.30,
        hold_duration_sec=2.0,
        retract_duration_sec=0.30,
    )

    flags = overlay.windowFlags()
    assert flags & Qt.WindowType.FramelessWindowHint
    assert flags & Qt.WindowType.WindowStaysOnTopHint
    assert flags & Qt.WindowType.WindowTransparentForInput
    assert flags & Qt.WindowType.WindowDoesNotAcceptFocus
    assert overlay.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    assert overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    finished_events = []
    overlay.animation_finished.connect(lambda: finished_events.append(True))

    overlay.point_to((960, 77), (1500, 120), "Notepad: Close button")
    app.processEvents()
    assert overlay.phase == AnimationPhase.EXTENDING

    # Jump to end of EXTENDING
    t0 = overlay._phase_started_at
    assert overlay.step_animation(t0 + 0.15) == AnimationPhase.EXTENDING
    assert 0.5 < overlay._progress < 1.0

    assert overlay.step_animation(t0 + 0.31) == AnimationPhase.HOLDING
    assert overlay._progress == 1.0

    # Hold halfway (1.0s < 2.0s) must stay HOLDING
    t_hold = overlay._phase_started_at
    assert overlay.step_animation(t_hold + 1.0) == AnimationPhase.HOLDING
    assert overlay._progress == 1.0

    # Hold completes at >= 2.0s -> RETRACTING
    assert overlay.step_animation(t_hold + 2.01) == AnimationPhase.RETRACTING

    # Retract shakes backwards and finishes
    t_ret = overlay._phase_started_at
    assert overlay.step_animation(t_ret + 0.15) == AnimationPhase.RETRACTING
    assert 0.0 < overlay._progress < 1.0

    assert overlay.step_animation(t_ret + 0.31) == AnimationPhase.FINISHED
    assert overlay._progress == 0.0
    assert overlay.isHidden()
    assert finished_events == [True]


def test_overlay_zero_distance_and_retrigger_edge_cases():
    app = _ensure_qapp()

    # Zero-distance ray returns origin safely without NaN or division by zero
    pts = compute_shaky_ray_points((500.0, 500.0), (500.0, 500.0), progress=1.0, phase_angle=0.5)
    assert len(pts) == 1
    assert pts[0].x() == 500.0 and pts[0].y() == 500.0

    # Re-triggering mid-hold smoothly resets phase back to EXTENDING towards new target
    overlay = ScreenPointerOverlay(extend_duration_sec=0.2, hold_duration_sec=2.0, retract_duration_sec=0.2)
    overlay.point_to((960, 77), (1910, 10), "Edge target")
    app.processEvents()
    overlay.step_animation(overlay._phase_started_at + 0.25)
    assert overlay.phase == AnimationPhase.HOLDING
    overlay.grab()  # Ensure screen-edge reticle pill renders without error

    overlay.point_to((960, 77), (200, 900), "New target", target_window_id="{ff-win}")
    app.processEvents()
    assert overlay.phase == AnimationPhase.EXTENDING
    assert overlay._target == (200.0, 900.0)
    assert overlay._target_window_id == "{ff-win}"


def test_pointer_translates_global_coordinates_on_target_display(monkeypatch):
    from PyQt6.QtCore import QPoint

    app = QApplication.instance() or QApplication(["pytest", "-platform", "offscreen"])
    overlay = ScreenPointerOverlay()
    monkeypatch.setattr(overlay, "_fit_to_screen", lambda target: QPoint(-1920, 100))
    overlay._start_animation_slot(50, 77, -1800, 160, "Chrome: Close tab")
    assert overlay._origin == (1970.0, -23.0)
    assert overlay._target == (120.0, 60.0)
    overlay.close()
    app.processEvents()
