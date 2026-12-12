"""Unit tests for CPU-only PhraseMatcher approximate NLU and slot extraction."""

import time

from src.core.phrase_matcher import PhraseMatcher, parse_duration_seconds


def test_parse_duration_seconds():
    assert parse_duration_seconds("set a 5 minute timer") == 300
    assert parse_duration_seconds("remind me in 90 seconds") == 90
    assert parse_duration_seconds("1 hour 30 minutes") == 5400
    assert parse_duration_seconds("twenty five minutes") == 1500
    assert parse_duration_seconds("forty-five seconds") == 45
    assert parse_duration_seconds("half an hour") == 1800
    assert parse_duration_seconds("no time mentioned") is None


def test_paraphrased_brightness_and_polarity_guards():
    matcher = PhraseMatcher()

    m1 = matcher.match("the screen is way too bright turn it down")
    assert m1 is not None
    assert m1.route_key == "BRIGHTNESS_DOWN"

    m2 = matcher.match("my display is hurting my eyes make it dimmer please")
    assert m2 is not None
    assert m2.route_key == "BRIGHTNESS_DOWN"

    m3 = matcher.match("it is too dark brighten the display")
    assert m3 is not None
    assert m3.route_key == "BRIGHTNESS_UP"

    m4 = matcher.match("change screen brightness to 45")
    assert m4 is not None
    assert m4.route_key == "BRIGHTNESS_SET"
    assert m4.value == 45


def test_paraphrased_system_window_timer_and_typos():
    matcher = PhraseMatcher()

    assert matcher.match("how much battery do i have left").route_key == "BATTERY_STATUS"
    assert matcher.match("enable blue light filter on display").route_key == "NIGHT_LIGHT_TOGGLE"
    assert matcher.match("lock my laptop now please").route_key == "LOCK_SCREEN"

    m_snap = matcher.match("move the firefox window to the left half")
    assert m_snap is not None
    assert m_snap.route_key == "WINDOW_SNAP_LEFT"
    assert m_snap.query == "firefox"

    m_timer = matcher.match("start countdown for 5 minutes")
    assert m_timer is not None
    assert m_timer.route_key == "TIMER_SET"
    assert m_timer.value == 300
    assert m_timer.query is None

    # Whisper typos / light corruption still resolve safely
    m_typo = matcher.match("lower scren briteness please")
    assert m_typo is not None
    assert m_typo.route_key == "BRIGHTNESS_DOWN"


def test_conversational_chatter_rejected_cleanly():
    matcher = PhraseMatcher()

    # Non-command chatter & false-positive idiom traps must NOT trigger any system action
    assert matcher.match("you might want to phrase it differently") is None
    assert matcher.match("i think dinner sounds good tonight") is None
    assert matcher.match("can you hear me okay") is None
    assert matcher.match("hi") is None
    assert matcher.match("lock me up") is None
    assert matcher.match("close to you") is None
    assert matcher.match("close enough") is None


def test_phrase_matcher_speed_under_15ms():
    matcher = PhraseMatcher()
    # Warm-up transform
    matcher.match("lower screen brightness")
    t0 = time.perf_counter()
    for _ in range(20):
        matcher.match("display is way too bright please dim it")
    avg_ms = ((time.perf_counter() - t0) * 1000.0) / 20.0
    assert avg_ms < 15.0, f"PhraseMatcher too slow: {avg_ms:.2f}ms"
