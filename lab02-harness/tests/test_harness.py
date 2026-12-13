"""Harness assembly tests: explicit settings, budget middleware, limit raising."""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from anlp_core.config import Settings

from anlp_harness.budgets import BudgetLedger
from anlp_harness.config import HarnessSettings
from anlp_harness.harness import build_harness, default_limits, tools_from_agent

from helpers import ScriptedModel, make_limits, tool_call


@tool
def echo(text: str) -> str:
    """Return the text back (a test tool)."""
    return text


def test_default_limits_from_settings() -> None:
    """The limits come from the harness settings."""
    hs = HarnessSettings(
        BUDGET_STEPS=7,
        BUDGET_TOOL_CALLS=9,
        BUDGET_WEB_SEARCHES=3,
        BUDGET_WEB_FETCHES=4,
        BUDGET_COMPACTIONS=2,
    )
    limits = default_limits(hs)
    assert limits["steps"] == 7
    assert limits["tool_calls"] == 9
    assert limits["web_searches"] == 3
    assert limits["web_fetches"] == 4
    assert limits["compactions"] == 2


async def test_build_harness_uses_explicit_lab_settings(
    settings: Settings, harness_settings: HarnessSettings, checkpointer: InMemorySaver
) -> None:
    """The harness uses the passed settings (paths do not leak into Lab 01)."""
    model = ScriptedModel(replies=[AIMessage(content="ok")])
    harness = await build_harness(
        settings=settings,
        harness=harness_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
    )
    assert harness.settings.lab_root == settings.lab_root
    assert harness.root == settings.workspace_root
    # Artifacts go to the passed directory, not to Lab 01.
    assert str(settings.lab_root) in str(harness.artifacts.root)


async def test_build_harness_skills_include_lab01(
    settings: Settings, harness_settings: HarnessSettings, checkpointer: InMemorySaver
) -> None:
    """Lab 01 skills are picked up along with the harness's own."""
    model = ScriptedModel(replies=[AIMessage(content="ok")])
    harness = await build_harness(
        settings=settings,
        harness=harness_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
    )
    names = {t.name for t in harness.extra_tools}
    assert "read_artifact" in names
    assert "read_range" in names


async def test_budget_middleware_stops_when_steps_exhausted(
    settings: Settings,
    harness_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    tmp_path: Path,
) -> None:
    """When steps are exhausted, the budget middleware stops the task."""
    harness_settings.budget_steps = 1
    ledger = BudgetLedger(tmp_path / "steps.sqlite", make_limits(steps=1), task_id="stop")
    model = ScriptedModel(
        replies=[
            tool_call("echo", {"text": "a"}, "c1"),
            tool_call("echo", {"text": "b"}, "c2"),
            AIMessage(content="should not reach this"),
        ]
    )
    harness = await build_harness(
        settings=settings,
        harness=harness_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
    )
    config = harness.run_config("budget-stop")
    result = await harness.agent.ainvoke({"messages": [HumanMessage("do a lot")]}, config)
    texts = [str(m.content) for m in result["messages"]]
    assert any("[PAUSED] budget" in t for t in texts)
    assert harness.ledger.spent("steps") == 1
    ledger.close()


async def test_budget_reconciles_usage_metadata(
    settings: Settings,
    harness_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    ledger: BudgetLedger,
) -> None:
    """Reconcile replaces the reserve with the actual usage from the model response."""
    model = ScriptedModel(
        replies=[
            AIMessage(
                content="answer",
                usage_metadata={
                    "input_tokens": 42,
                    "output_tokens": 7,
                    "total_tokens": 49,
                },
            )
        ]
    )
    harness = await build_harness(
        settings=settings,
        harness=harness_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
    )
    config = harness.run_config("reconcile")
    await harness.agent.ainvoke({"messages": [HumanMessage("hello")]}, config)
    assert harness.ledger.spent("llm_input_tokens") == 42
    assert harness.ledger.spent("llm_output_tokens") == 7
    assert harness.ledger.reserved("llm_input_tokens") == 0


async def test_raise_limits_through_harness(
    settings: Settings,
    harness_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    tmp_path: Path,
) -> None:
    """Raising a limit through the harness keeps the accumulated spend."""
    harness_settings.budget_steps = 1
    ledger = BudgetLedger(tmp_path / "raise.sqlite", make_limits(steps=1), task_id="raise")
    model = ScriptedModel(replies=[AIMessage(content="ok")])
    harness = await build_harness(
        settings=settings,
        harness=harness_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
    )
    await harness.agent.ainvoke(
        {"messages": [HumanMessage("hello")]}, harness.run_config("raise")
    )
    spent_before = harness.ledger.spent("steps")
    snapshot = harness.ledger.raise_limits({"steps": 50})
    assert snapshot["steps"]["limit"] == 50
    assert snapshot["steps"]["spent"] == spent_before
    ledger.close()


async def test_tools_from_agent_returns_tools(
    settings: Settings, harness_settings: HarnessSettings, checkpointer: InMemorySaver
) -> None:
    """`tools_from_agent` pulls the graph's tools for schema estimation."""
    model = ScriptedModel(replies=[AIMessage(content="ok")])
    harness = await build_harness(
        settings=settings,
        harness=harness_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
    )
    tools = tools_from_agent(harness.agent)
    assert len(tools) > 0


async def test_run_turn_returns_messages(
    settings: Settings, harness_settings: HarnessSettings, checkpointer: InMemorySaver
) -> None:
    """`run_turn` returns the history with the model response."""
    model = ScriptedModel(replies=[AIMessage(content="done")])
    harness = await build_harness(
        settings=settings,
        harness=harness_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
    )
    result = await harness.run_turn("hello", thread_id="turn")
    assert result["messages"][-1].content == "done"
    assert isinstance(result["messages"][0], HumanMessage)
