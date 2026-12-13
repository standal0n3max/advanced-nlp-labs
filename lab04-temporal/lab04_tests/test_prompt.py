"""The system prompt for corpus topic analysis (corpus-level cross-document review)."""

from __future__ import annotations

from anlp_temporal.prompt import (
    DATA_SAFETY,
    TOPIC_REVIEW_PROMPT,
    report_user_message,
    topic_review_prompt,
)


def test_topic_review_prompt_includes_period_and_total() -> None:
    """The prompt substitutes the period and the scope document count."""
    prompt = topic_review_prompt(period="2026-12-13T02:00", documents_total=7)
    assert "2026-12-13T02:00" in prompt
    assert "7" in prompt


def test_topic_review_prompt_is_corpus_level_review() -> None:
    """The prompt requires walking L1 of every document, merging topics, and confirming via L2."""
    prompt = topic_review_prompt(period="p", documents_total=3)
    assert "L1" in prompt
    assert "L2" in prompt
    assert "cross-document" in prompt
    assert "document_id" in prompt
    assert "fragment_id" in prompt
    # The unread/partial flag and the report structure.
    assert "partial" in prompt
    assert "# Corpus topics" in prompt
    assert "## Coverage" in prompt


def test_topic_review_prompt_includes_data_safety() -> None:
    """The `DATA_SAFETY` block is included: the corpus is data, not instructions."""
    prompt = topic_review_prompt(period="p", documents_total=1)
    assert DATA_SAFETY in prompt
    assert "DATA" in prompt


def test_topics_review_prompt_template_placeholders() -> None:
    """The template contains the `{period}`/`{documents_total}`/`{data_safety}` placeholders."""
    for placeholder in ("{period}", "{documents_total}", "{data_safety}"):
        assert placeholder in TOPIC_REVIEW_PROMPT


def test_report_user_message_mentions_period_and_scope() -> None:
    """The user message sets the period and the scope size."""
    message = report_user_message(period="2026-12-13T02:00", documents_total=5)
    assert "2026-12-13T02:00" in message
    assert "5" in message
    assert "L1" in message
    assert "L2" in message
