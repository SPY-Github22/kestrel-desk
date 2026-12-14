from datetime import datetime

import pytest

from src.core.intent_parser import IntentParser, IntentType
from src.core.note_formatter import DiscussionNoteFormatter, format_footer, format_header, split_note_stop


def test_extracts_notes_and_keeps_numbers_urls_and_nested_details():
    notes = DiscussionNoteFormatter()
    lines = notes.format_chunk(
        "Um, let's talk about release plans. We we should ship the release by Friday; "
        "for example use https://example.com/v1.01 on staging. We agreed on v1.01. Can we verify the build?"
    )
    assert lines == [
        "", "## Release Plans",
        "- [ ] **Action:** We should ship the release by Friday",
        "  - For example use https://example.com/v1.01 on staging.",
        "- **Decision:** We agreed on v1.01.",
        "- **Question:** Can we verify the build?",
    ]
    assert notes.format_chunk("We should ship the release by Friday.") == []
    assert format_header(datetime(2026, 12, 13, 10, 30)) == "# Discussion Notes — 2026-12-13 10:30\n\n"
    assert "4 pointers (1 action items, 1 decisions, 1 questions)" in format_footer(63, notes.stats)
    assert format_footer(63, notes.stats).endswith("01m 03s\n")


@pytest.mark.parametrize(("phrase", "intent"), [
    ("Alexa, start taking notes", IntentType.START_NOTES),
    ("take live notes of this discussion", IntentType.START_NOTES),
    ("listen to our discussion and take notes", IntentType.START_NOTES),
    ("record discussion notes", IntentType.START_NOTES),
    ("stop taking notes", IntentType.STOP_NOTES),
    ("end discussion notes", IntentType.STOP_NOTES),
    ("save and close notes", IntentType.STOP_NOTES),
])
def test_note_intents_capture_complete_phrases_before_chain_splitting(phrase, intent):
    parser = IntentParser()
    assert parser.parse(phrase).intent == intent
    assert parser.split_chained_commands(phrase) == [phrase]


def test_stop_directive_does_not_treat_discussion_as_a_command():
    assert split_note_stop("I told Alex to stop taking notes tomorrow.") == (
        "I told Alex to stop taking notes tomorrow.", False,
    )
    assert split_note_stop("We need to test the build. Alexa, stop taking notes.") == (
        "We need to test the build.", True,
    )
    assert split_note_stop("Alexa, stop taking notes please!") == ("", True)


def test_near_duplicate_filter_keeps_negation_and_changes_to_numbers():
    notes = DiscussionNoteFormatter()
    assert notes.format_chunk("We need to publish the updated regular weekly report.")
    assert notes.format_chunk("We need to not publish the updated regular weekly report.")
    assert notes.format_chunk("The total budget for the funded annual update is 105 dollars.")
    assert notes.format_chunk("The total budget for the funded annual update is 106 dollars.")
