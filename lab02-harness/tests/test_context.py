"""Тесты оценки контекста и подсчёта токенов."""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool

from anlp_harness.context import (
    context_report,
    estimate_request_tokens,
    fits_working_window,
    needs_compaction,
)
from anlp_harness.tokens import (
    count_message_tokens,
    count_text_tokens,
    count_tool_schema_tokens,
    estimate_input_tokens,
    usage_from_message,
)


@tool
def echo(text: str) -> str:
    """Вернуть текст обратно (тестовый инструмент)."""
    return text


def test_count_text_tokens_scales_with_length() -> None:
    """Более длинный текст даёт больше токенов."""
    short = count_text_tokens("привет")
    long = count_text_tokens("привет " * 1000)
    assert long > short
    assert count_text_tokens("") == 0


def test_count_message_tokens() -> None:
    """Список сообщений считается; пустой список — 0."""
    assert count_message_tokens([]) == 0
    assert count_message_tokens([HumanMessage("привет")]) > 0


def test_count_tool_schema_tokens() -> None:
    """Схема инструмента добавляет токены; без инструментов — 0."""
    assert count_tool_schema_tokens([]) == 0
    assert count_tool_schema_tokens([echo]) > 0


def test_estimate_input_includes_all_parts() -> None:
    """Оценка включает messages, промпт, skills, схемы, резерв и запас."""
    messages = [HumanMessage("вопрос")]
    base = estimate_input_tokens(messages=messages, system_prompt="")
    with_prompt = estimate_input_tokens(messages=messages, system_prompt="система " * 100)
    with_tools = estimate_input_tokens(messages=messages, system_prompt="", tools=[echo])
    with_reserve = estimate_input_tokens(
        messages=messages, system_prompt="", output_reservation=500
    )
    with_margin = estimate_input_tokens(
        messages=messages, system_prompt="", margin_ratio=0.5
    )
    assert with_prompt > base
    assert with_tools > base
    assert with_reserve == base + 500
    assert with_margin > base


def test_estimate_request_tokens_matches_tokens_module() -> None:
    """`context.estimate_request_tokens` — тонкая обёртка над `tokens`."""
    messages = [HumanMessage("x")]
    assert estimate_request_tokens(
        messages=messages, system_prompt="sys"
    ) == estimate_input_tokens(messages=messages, system_prompt="sys")


def test_fits_working_window() -> None:
    """Граница рабочего окна включительна."""
    assert fits_working_window(estimated_tokens=100, working_context_limit=100) is True
    assert fits_working_window(estimated_tokens=101, working_context_limit=100) is False


def test_needs_compaction() -> None:
    """Большая история требует компактификации при малом рабочем окне."""
    big = [HumanMessage("слово " * 5000)]
    assert (
        needs_compaction(
            messages=big,
            system_prompt="",
            skills_text="",
            tools=[],
            working_context_limit=1000,
            output_reservation=0,
            margin_ratio=0.0,
        )
        is True
    )
    assert (
        needs_compaction(
            messages=[HumanMessage("ок")],
            system_prompt="",
            skills_text="",
            tools=[],
            working_context_limit=10_000,
            output_reservation=0,
            margin_ratio=0.0,
        )
        is False
    )


def test_context_report_fields() -> None:
    """Отчёт содержит оценку, окно, резерв и флаг вхождения."""
    report = context_report(
        messages=[HumanMessage("x")],
        system_prompt="sys",
        skills_text="",
        tools=[],
        working_context_limit=100_000,
        output_reservation=100,
        margin_ratio=0.05,
    )
    assert report["fits"] is True
    assert report["working_context_limit"] == 100_000
    assert report["output_reservation"] == 100
    assert isinstance(report["estimated_input_tokens"], int)


def test_usage_from_message() -> None:
    """`usage_metadata` извлекается только из AI-сообщения с usage."""
    ai = AIMessage(
        content="x",
        usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
    )
    assert usage_from_message(ai) == (10, 5)
    assert usage_from_message(AIMessage(content="x")) is None
    assert usage_from_message(SystemMessage(content="s")) is None
