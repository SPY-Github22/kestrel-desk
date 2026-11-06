"""Unit tests for AlexaLockscreenWidget and GlowingCircle."""

import pytest
from PyQt6.QtWidgets import QApplication
from src.circle_widget import AlexaLockscreenWidget, CircleState, GlowingCircle


@pytest.fixture(scope="session")
def qapp():
    """Create a headless offscreen QApplication instance for testing."""
    app = QApplication.instance()
    if app is None:
        app = QApplication(["-platform", "offscreen"])
    return app


def test_glowing_circle_initialization(qapp):
    circle = GlowingCircle(diameter=120)
    assert circle.diameter == 120
    assert circle.state == CircleState.IDLE
    assert circle.width() == 160
    assert circle.height() == 160

    # Test state changes
    circle.set_state(CircleState.LISTENING)
    assert circle.state == CircleState.LISTENING

    circle.set_state(CircleState.PROCESSING)
    assert circle.state == CircleState.PROCESSING

    circle.set_state(CircleState.RESPONDING)
    assert circle.state == CircleState.RESPONDING

    # Test animation tick
    initial_phase = circle.pulse_phase
    circle._on_animation_tick()
    assert circle.pulse_phase != initial_phase


def test_widget_show_status(qapp):
    widget = AlexaLockscreenWidget(diameter=100)
    widget.show()
    qapp.processEvents()

    assert widget.circle.state == CircleState.IDLE
    assert widget.label.isHidden()

    # Show a playing status
    widget.show_status("Playing: Bohemian Rhapsody", state=CircleState.RESPONDING, duration_sec=2.0)
    qapp.processEvents()

    assert widget.circle.state == CircleState.RESPONDING
    assert widget.label.text() == "Playing: Bohemian Rhapsody"
    assert not widget.label.isHidden()

    # Clear status text
    widget._clear_status_text()
    assert widget.label.isHidden()
    assert widget.circle.state == CircleState.IDLE


def test_widget_state_updates(qapp):
    widget = AlexaLockscreenWidget(diameter=100)
    widget.update_state(CircleState.LISTENING)
    qapp.processEvents()
    assert widget.circle.state == CircleState.LISTENING

    widget.update_state(CircleState.PROCESSING)
    qapp.processEvents()
    assert widget.circle.state == CircleState.PROCESSING
