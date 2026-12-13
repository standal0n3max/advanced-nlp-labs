"""Tests for context estimation and token counting."""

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
    """Return the text back (a test tool)."""
    return text


def test_count_text_tokens_scales_with_length() -> None:
    """Longer text yields more tokens."""
    short = count_text_tokens("hello")
    long = count_text_tokens("hello " * 1000)
    assert long > short
    assert count_text_tokens("") == 0


def test_count_message_tokens() -> None:
    """A message list is counted; an empty list is 0."""
    assert count_message_tokens([]) == 0
    assert count_message_tokens([HumanMessage("hello")]) > 0


def test_count_tool_schema_tokens() -> None:
    """A tool schema adds tokens; with no tools it is 0."""
    assert count_tool_schema_tokens([]) == 0
    assert count_tool_schema_tokens([echo]) > 0


def test_estimate_input_includes_all_parts() -> None:
    """The estimate includes messages, prompt, skills, schemas, reserve, and margin."""
    messages = [HumanMessage("question")]
    base = estimate_input_tokens(messages=messages, system_prompt="")
    with_prompt = estimate_input_tokens(messages=messages, system_prompt="system " * 100)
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
    """`context.estimate_request_tokens` is a thin wrapper over `tokens`."""
    messages = [HumanMessage("x")]
    assert estimate_request_tokens(
        messages=messages, system_prompt="sys"
    ) == estimate_input_tokens(messages=messages, system_prompt="sys")


def test_fits_working_window() -> None:
    """The working window boundary is inclusive."""
    assert fits_working_window(estimated_tokens=100, working_context_limit=100) is True
    assert fits_working_window(estimated_tokens=101, working_context_limit=100) is False


def test_needs_compaction() -> None:
    """A large history needs compaction when the working window is small."""
    big = [HumanMessage("word " * 5000)]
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
            messages=[HumanMessage("ok")],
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
    """The report carries the estimate, window, reserve, and the fits flag."""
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
    """`usage_metadata` is extracted only from an AI message that carries usage."""
    ai = AIMessage(
        content="x",
        usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
    )
    assert usage_from_message(ai) == (10, 5)
    assert usage_from_message(AIMessage(content="x")) is None
    assert usage_from_message(SystemMessage(content="s")) is None
