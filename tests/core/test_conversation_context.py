"""Unit tests for ConversationContext multi-turn memory and reference resolution."""

from src.core.conversation_context import ConversationContext


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_three_sentence_multi_turn_resolution():
    clock = _FakeClock()
    ctx = ConversationContext(ttl_sec=90.0, clock=clock)

    # Sentence 1: Locate Firefox close button
    ctx.record_turn(
        raw_text="where to close firefox",
        intent_name="FIND_ON_SCREEN",
        app="firefox",
        window_id="{ff-1}",
        target_action="close",
        target_point=(1898, 58),
        target_label="Firefox: Close button",
    )

    # Sentence 2: "actually minimize it instead"
    clock.advance(5.0)
    resolved_2 = ctx.resolve_text("actually minimize it instead")
    assert resolved_2 == "minimize firefox"
    ctx.record_turn(
        raw_text="actually minimize it instead",
        intent_name="WINDOW_ACTION",
        app="firefox",
        window_id="{ff-1}",
        target_action="minimize",
    )

    # Minimizing clears stale close-button point so "click it" won't hit empty air
    assert ctx.resolve_click_target("click it") is None

    # Sentence 3: "bring it back up and snap that window left"
    clock.advance(4.0)
    resolved_3 = ctx.resolve_text("bring it back up")
    assert resolved_3 == "restore firefox"

    resolved_4 = ctx.resolve_text("snap that window left")
    assert resolved_4 == "snap firefox left"


def test_topic_shift_followup_preserves_prior_action():
    clock = _FakeClock()
    ctx = ConversationContext(ttl_sec=90.0, clock=clock)

    ctx.record_turn(
        raw_text="where to close firefox",
        intent_name="FIND_ON_SCREEN",
        app="firefox",
        target_action="close",
        target_point=(1898, 58),
    )

    clock.advance(3.0)
    assert ctx.resolve_text("what about notepad?") == "where to close notepad"
    assert ctx.resolve_text("same for chrome please") == "where to close chrome"


def test_chrome_followups_reuse_a_recent_site_independently_of_the_active_app():
    clock = _FakeClock()
    ctx = ConversationContext(ttl_sec=90.0, clock=clock)
    site = "https://example.com/Case?Topic=that"
    ctx.record_turn("open site", "OPEN_IN_CHROME", app="chrome", target_action="open", query=site)
    assert ctx.resolve_text("what about GitHub?") == "open GitHub in chrome"
    assert ctx.resolve_text("what about battery?") == "what about battery?"
    clock.advance(45.0)
    ctx.record_turn("open firefox", "OPEN_APP", app="firefox", target_action="open")
    assert ctx.resolve_text("Alexa, open it in Chrome") == f"open {site} in chrome"
    clock.advance(46.0)
    assert ctx.resolve_text("open it in Chrome") == "open it in Chrome"


def test_click_there_uses_last_target_point():
    clock = _FakeClock()
    ctx = ConversationContext(ttl_sec=90.0, clock=clock)

    ctx.record_turn(
        raw_text="where is ChatGPT tab",
        intent_name="FIND_ON_SCREEN",
        app="firefox",
        window_id="{ff-1}",
        target_action="ocr_text",
        target_point=(520, 56),
        target_label="ChatGPT",
    )

    click_info = ctx.resolve_click_target("click there")
    assert click_info is not None
    assert click_info["point"] == (520, 56)
    assert click_info["label"] == "ChatGPT"
    assert click_info["window_id"] == "{ff-1}"


def test_ttl_expiration_clears_stale_context():
    clock = _FakeClock()
    ctx = ConversationContext(ttl_sec=60.0, clock=clock)

    ctx.record_turn(
        raw_text="open notepad",
        intent_name="OPEN_APP",
        app="notepad",
        target_action="open",
        target_point=(960, 54),
    )

    clock.advance(61.0)
    snap = ctx.get_snapshot()
    assert snap["active_app"] is None
    assert snap["turn_count"] == 0
    assert ctx.resolve_text("minimize it") == "minimize it"
    assert ctx.resolve_click_target("click that") is None


def test_playback_and_conversational_pronouns_not_corrupted():
    clock = _FakeClock()
    ctx = ConversationContext(ttl_sec=90.0, clock=clock)
    ctx.record_turn(
        raw_text="open firefox",
        intent_name="OPEN_APP",
        app="firefox",
        target_action="open",
    )

    # Media / conversational sentences must NOT replace "it" with "firefox"
    assert ctx.resolve_text("turn it up") == "turn it up"
    assert ctx.resolve_text("what time is it") == "what time is it"
    assert ctx.resolve_text("pause it") == "pause it"


def test_topic_shift_does_not_corrupt_system_commands():
    clock = _FakeClock()
    ctx = ConversationContext(ttl_sec=90.0, clock=clock)
    ctx.record_turn("minimize firefox", "WINDOW_ACTION", app="firefox", target_action="minimize")

    assert ctx.resolve_text("now scroll down") == "now scroll down"
    assert ctx.resolve_text("now lock screen") == "now lock screen"
    assert ctx.resolve_text("what about battery") == "what about battery"
    assert ctx.resolve_text("what about my timer") == "what about my timer"
    assert ctx.is_anaphoric_click("click there") is True
    assert ctx.is_anaphoric_click("click Save button") is False


def test_plural_pronouns_resolve_smartly_without_corrupting_non_desktop_phrases():
    clock = _FakeClock()
    ctx = ConversationContext(ttl_sec=90.0, clock=clock)
    ctx.record_turn("open two terminals", "OPEN_APP", app="terminal", app_count=2, target_action="open")

    clock.advance(10.0)
    assert ctx.resolve_text("open antigravity cli in one of them") == "open antigravity cli in one of the terminals"
    assert ctx.resolve_text("put them on the left 50/50") == "put the 2 terminals on the left 50/50"
    assert ctx.resolve_text("run htop in the second one") == "run htop in second terminal"

    # Non-desktop verbs must NEVER be rewritten!
    assert ctx.resolve_text("play them") == "play them"
    assert ctx.resolve_text("tell them hello") == "tell them hello"
    assert ctx.resolve_text("I like one of them") == "I like one of them"


def test_recall_turn_steps_backward_and_reports_oldest():
    clock = _FakeClock()
    ctx = ConversationContext(ttl_sec=90.0, clock=clock)
    assert ctx.recall_turn(step_back=False) == (None, "empty")

    ctx.record_turn("what time is it", "SYSTEM_TIME")
    ctx.record_turn("open firefox", "OPEN_APP", app="firefox")
    ctx.record_turn("system status", "SYSTEM_STATUS")

    rec1, st1 = ctx.recall_turn(step_back=False)
    assert st1 == "ok" and rec1 is not None and rec1.raw_text == "system status"

    rec2, st2 = ctx.recall_turn(step_back=True)
    assert st2 == "ok" and rec2 is not None and rec2.raw_text == "open firefox"

    rec3, st3 = ctx.recall_turn(step_back=True)
    assert st3 == "ok" and rec3 is not None and rec3.raw_text == "what time is it"

    rec4, st4 = ctx.recall_turn(step_back=True)
    assert st4 == "oldest" and rec4 is None
