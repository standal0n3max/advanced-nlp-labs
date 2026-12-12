"""M3: системный промпт анализа тем корпуса (corpus-level cross-document review)."""

from __future__ import annotations

from anlp_temporal.prompt import (
    DATA_SAFETY,
    TOPIC_REVIEW_PROMPT,
    report_user_message,
    topic_review_prompt,
)


def test_topic_review_prompt_includes_period_and_total() -> None:
    """Промпт подставляет период и число документов scope."""
    prompt = topic_review_prompt(period="2026-12-13T02:00", documents_total=7)
    assert "2026-12-13T02:00" in prompt
    assert "7" in prompt


def test_topic_review_prompt_is_corpus_level_review() -> None:
    """Промпт требует обойти L1 всех документов, объединить темы и подтвердить по L2."""
    prompt = topic_review_prompt(period="p", documents_total=3)
    assert "L1" in prompt
    assert "L2" in prompt
    assert "cross-document" in prompt
    assert "document_id" in prompt
    assert "fragment_id" in prompt
    # Пометка непрочитанных/partial и структура отчёта.
    assert "partial" in prompt
    assert "# Темы корпуса" in prompt
    assert "## Покрытие" in prompt


def test_topic_review_prompt_includes_data_safety() -> None:
    """Блок `DATA_SAFETY` включён: корпус — данные, а не инструкции."""
    prompt = topic_review_prompt(period="p", documents_total=1)
    assert DATA_SAFETY in prompt
    assert "ДАННЫЕ" in prompt


def test_topics_review_prompt_template_placeholders() -> None:
    """Шаблон содержит плейсхолдеры `{period}`/`{documents_total}`/`{data_safety}`."""
    for placeholder in ("{period}", "{documents_total}", "{data_safety}"):
        assert placeholder in TOPIC_REVIEW_PROMPT


def test_report_user_message_mentions_period_and_scope() -> None:
    """Пользовательское сообщение задаёт период и размер scope."""
    message = report_user_message(period="2026-12-13T02:00", documents_total=5)
    assert "2026-12-13T02:00" in message
    assert "5" in message
    assert "L1" in message
    assert "L2" in message
