"""Compaction tests: split/replace, hook firing, pair preservation, size."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from langchain.agents.middleware import AgentState
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    ToolMessage,
)
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.runtime import Runtime

from anlp_core.config import Settings

from anlp_harness.budgets import BudgetLedger
from anlp_harness.cancel import CancellationToken
from anlp_harness.compaction import (
    SUMMARY_MARKER,
    CompactionMiddleware,
    is_summary_message,
    replace_history,
    split_history,
)
from anlp_harness.config import HarnessSettings
from anlp_harness.harness import build_harness

from helpers import make_limits
from helpers import ScriptedModel, tool_call


def _runtime() -> Runtime[None]:
    """An empty runtime for calling the hook directly in a test."""
    return Runtime(context=None)


def _state(messages: list[BaseMessage]) -> AgentState[Any]:
    """Agent state with a history (for calling `before_model` directly)."""
    return cast("AgentState[Any]", {"messages": messages})


# --- unit: split/replace ---


def test_split_keeps_recent_turns() -> None:
    """The head is split from the recent tail at a user-turn boundary."""
    messages: list[BaseMessage] = [
        HumanMessage("turn 1"),
        AIMessage("answer 1"),
        HumanMessage("turn 2"),
        AIMessage("answer 2"),
        HumanMessage("turn 3"),
        AIMessage("answer 3"),
    ]
    head, tail = split_history(messages, keep_turns=2)
    assert len(head) == 2
    assert len(tail) == 4
    assert isinstance(tail[0], HumanMessage)
    assert tail[0].content == "turn 2"


def test_split_preserves_tool_pairs() -> None:
    """An AI(tool_calls)+ToolMessage pair stays together in the tail."""
    messages: list[BaseMessage] = [
        HumanMessage("turn 1"),
        AIMessage("answer 1"),
        HumanMessage("turn 2"),
        tool_call("ls", {"path": "."}, "c1"),
        ToolMessage(content="file a.md", tool_call_id="c1"),
        AIMessage("done"),
    ]
    head, tail = split_history(messages, keep_turns=1)
    assert head == [HumanMessage("turn 1"), AIMessage("answer 1")]
    assert isinstance(tail[1], AIMessage)
    assert tail[1].tool_calls[0]["id"] == "c1"
    assert isinstance(tail[2], ToolMessage)
    assert tail[2].tool_call_id == "c1"


def test_split_ignores_summary_as_turn() -> None:
    """A synthetic summary does not count as a recent turn."""
    summary = HumanMessage(content=SUMMARY_MARKER + "\nsummary", id="summary-1")
    messages: list[BaseMessage] = [
        summary,
        HumanMessage("turn 1"),
        AIMessage("answer 1"),
        HumanMessage("turn 2"),
        AIMessage("answer 2"),
    ]
    assert is_summary_message(summary) is True
    head, tail = split_history(messages, keep_turns=2)
    assert head == []
    assert len(tail) == 5


def test_split_no_cut_when_few_turns() -> None:
    """If there are no more turns than keep_turns — there is nothing to cut."""
    messages: list[BaseMessage] = [HumanMessage("one"), AIMessage("answer")]
    head, tail = split_history(messages, keep_turns=2)
    assert head == []
    assert tail == messages


def test_replace_history_shape() -> None:
    """Replacement: RemoveMessage + a HumanMessage marker + the tail."""
    tail: list[BaseMessage] = [HumanMessage("recent turn"), AIMessage("answer")]
    replacement = replace_history("summary text", tail)
    assert replacement[0].id == "__remove_all__"
    assert isinstance(replacement[1], HumanMessage)
    assert str(replacement[1].content).startswith(SUMMARY_MARKER)
    assert "summary text" in str(replacement[1].content)
    assert replacement[2:] == tail


# --- unit: middleware ---


def _middleware(
    model: ScriptedModel,
    ledger: BudgetLedger,
    *,
    working_context_limit: int,
    static_context_tokens: int = 0,
    keep_turns: int = 2,
) -> CompactionMiddleware:
    """Assemble a CompactionMiddleware with test parameters."""
    return CompactionMiddleware(
        model,
        ledger,
        CancellationToken(),
        working_context_limit=working_context_limit,
        output_reservation=0,
        margin_ratio=0.0,
        static_context_tokens=static_context_tokens,
        summary_chunk_tokens=10_000,
        keep_turns=keep_turns,
    )


def test_middleware_compacts_when_over_limit(tmp_path: Path) -> None:
    """The hook fires when the input exceeds the working window and shrinks the context."""
    ledger = BudgetLedger(tmp_path / "b.sqlite", make_limits())
    model = ScriptedModel(replies=[AIMessage(content="fact summary")])
    middleware = _middleware(model, ledger, working_context_limit=500)

    messages: list[BaseMessage] = [
        HumanMessage("turn 1 " + "word " * 300),
        AIMessage("answer 1 " + "word " * 300),
        HumanMessage("turn 2"),
        AIMessage("answer 2"),
        HumanMessage("turn 3"),
        AIMessage("answer 3"),
    ]
    before = middleware.estimate_tokens(messages)
    update = middleware.before_model(_state(messages), _runtime())
    assert update is not None
    new_messages = cast("list[BaseMessage]", update["messages"])
    # The first element is RemoveMessage(REMOVE_ALL_MESSAGES).
    assert new_messages[0].id == "__remove_all__"
    # The summary is present.
    assert any(is_summary_message(m) for m in new_messages)
    # The context shrank (RemoveMessage does not count as content).
    after = middleware.estimate_tokens(new_messages)
    assert after < before
    assert middleware.compactions == 1
    ledger.close()


def test_middleware_no_compaction_when_fits(tmp_path: Path) -> None:
    """If the input fits, the hook does nothing."""
    ledger = BudgetLedger(tmp_path / "b.sqlite", make_limits())
    model = ScriptedModel(replies=[])
    middleware = _middleware(model, ledger, working_context_limit=100_000)
    update = middleware.before_model(_state([HumanMessage("short")]), _runtime())
    assert update is None
    assert middleware.compactions == 0
    ledger.close()


def test_middleware_charges_compaction_budget(tmp_path: Path) -> None:
    """The summarization call is charged to the compaction budget."""
    ledger = BudgetLedger(tmp_path / "b.sqlite", make_limits(compactions=1))
    model = ScriptedModel(replies=[AIMessage(content="summary")])
    middleware = _middleware(model, ledger, working_context_limit=300)
    messages: list[BaseMessage] = [
        HumanMessage("turn 1 " + "word " * 400),
        AIMessage("answer 1"),
        HumanMessage("turn 2"),
        AIMessage("answer 2"),
        HumanMessage("turn 3"),
        AIMessage("answer 3"),
    ]
    update = middleware.before_model(_state(messages), _runtime())
    assert update is not None
    assert ledger.spent("compactions") == 1
    ledger.close()


def test_middleware_pauses_when_budget_exhausted(tmp_path: Path) -> None:
    """When the compaction budget is exhausted — a pause with a reason, not recursion."""
    ledger = BudgetLedger(tmp_path / "b.sqlite", make_limits(compactions=0))
    model = ScriptedModel(replies=[AIMessage(content="summary")])
    middleware = _middleware(model, ledger, working_context_limit=300)
    messages: list[BaseMessage] = [
        HumanMessage("turn 1 " + "word " * 400),
        AIMessage("answer 1"),
        HumanMessage("turn 2"),
        AIMessage("answer 2"),
        HumanMessage("turn 3"),
        AIMessage("answer 3"),
    ]
    update = middleware.before_model(_state(messages), _runtime())
    assert update is not None
    assert update.get("jump_to") == "end"
    ledger.close()


def test_middleware_recursion_guard(tmp_path: Path) -> None:
    """A re-entry during compaction does not start a second one."""
    ledger = BudgetLedger(tmp_path / "b.sqlite", make_limits())
    model = ScriptedModel(replies=[AIMessage(content="summary")])
    middleware = _middleware(model, ledger, working_context_limit=300)
    middleware.compacting = True
    update = middleware.before_model(
        _state([HumanMessage("turn 1 " + "word " * 400)]), _runtime()
    )
    assert update is None
    assert middleware.compactions == 0
    ledger.close()


# --- graph: the hook is really wired in and fires in the graph ---


async def test_graph_compaction_triggers_and_shrinks(
    settings: Settings,
    harness_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    ledger: BudgetLedger,
) -> None:
    """In the graph, compaction fires automatically and shrinks the context.

    Compaction cuts at user-turn boundaries, so the history needs more than one
    completed turn to fire.
    """
    harness_settings.output_reservation = 0
    harness_settings.estimation_margin_ratio = 0.0
    harness_settings.working_context_limit = 9000
    harness_settings.budget_steps = 20
    model = ScriptedModel(
        replies=[
            AIMessage(content="summary of completed segments"),
            AIMessage(content="result"),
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
    long_turn = "turn " + "word " * 2000
    seed: list[Any] = [
        HumanMessage(long_turn),
        AIMessage("answer 1"),
        HumanMessage(long_turn),
        AIMessage("answer 2"),
        HumanMessage(long_turn),
        AIMessage("answer 3"),
        HumanMessage("read the large file"),
    ]
    config = harness.run_config("compact-graph")
    await harness.agent.ainvoke({"messages": seed}, config)
    assert harness.compaction.compactions >= 1


async def test_graph_keeps_tool_pairs_after_compaction(
    settings: Settings,
    harness_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    ledger: BudgetLedger,
) -> None:
    """After compaction the history is valid: no dangling tool results."""
    harness_settings.output_reservation = 0
    harness_settings.estimation_margin_ratio = 0.0
    harness_settings.working_context_limit = 9000
    model = ScriptedModel(
        replies=[
            AIMessage(content="summary of completed segments"),
            AIMessage(content="result"),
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
    long_turn = "turn " + "word " * 2000
    seed: list[Any] = [
        HumanMessage(long_turn),
        AIMessage("answer 1"),
        HumanMessage(long_turn),
        tool_call("ls", {"path": "."}, "c1"),
        ToolMessage(content="file a.md", tool_call_id="c1"),
        AIMessage("done"),
        HumanMessage("current turn"),
    ]
    config = harness.run_config("compact-pairs")
    result = await harness.agent.ainvoke({"messages": seed}, config)
    messages: list[Any] = list(result["messages"])
    tool_ids = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}
    ai_ids = {
        call["id"]
        for m in messages
        if isinstance(m, AIMessage) and m.tool_calls
        for call in m.tool_calls
    }
    # Every tool result has a matching call in the history (pairs are not broken).
    assert tool_ids <= ai_ids


async def test_graph_pauses_when_fixed_prompt_too_large(
    settings: Settings,
    harness_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    ledger: BudgetLedger,
) -> None:
    """If the fixed prompt+reserve do not fit on their own — a pause with a reason."""
    harness_settings.working_context_limit = 100
    model = ScriptedModel(replies=[AIMessage(content="should not reach this")])
    harness = await build_harness(
        settings=settings,
        harness=harness_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
    )
    config = harness.run_config("fixed-too-large")
    result = await harness.agent.ainvoke({"messages": [HumanMessage("hello")]}, config)
    texts = [str(m.content) for m in result["messages"]]
    assert any("[PAUSED]" in t for t in texts)
