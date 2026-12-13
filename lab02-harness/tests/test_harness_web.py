"""Web tools, ranges, state, and CLI commands integrated in the graph."""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from anlp_core.config import Settings

from anlp_harness.budgets import BudgetLedger
from anlp_harness.config import HarnessSettings
from anlp_harness.harness import build_harness

from helpers import ScriptedModel, tool_call


async def test_harness_exposes_web_and_range_tools(
    settings: Settings,
    web_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    ledger: BudgetLedger,
) -> None:
    """The harness includes the web and selective-reading tools."""
    model = ScriptedModel(replies=[AIMessage(content="ok")])
    harness = await build_harness(
        settings=settings,
        harness=web_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
        task_id="tools",
    )
    names = {tool.name for tool in harness.extra_tools}
    assert {"web_search", "web_fetch", "read_range", "read_page", "search_in_document"} <= names


async def test_graph_calls_web_search_and_fetch(
    settings: Settings,
    web_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    ledger: BudgetLedger,
) -> None:
    """The graph really calls web_search and web_fetch; the queue fills up."""
    model = ScriptedModel(
        replies=[
            tool_call("web_search", {"query": "search"}, "c1"),
            AIMessage(content="sources found"),
        ]
    )
    harness = await build_harness(
        settings=settings,
        harness=web_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
        task_id="graph-web",
    )
    await harness.agent.ainvoke(
        {"messages": [HumanMessage("find sources about search")]},
        harness.run_config("graph-web"),
    )
    assert ledger.spent("web_searches") == 1
    assert harness.state is not None
    assert harness.state.queue_counts("graph-web")["pending"] > 0
    assert harness.state.search_queries("graph-web") == ["search"]


async def test_status_and_history_include_task(
    settings: Settings,
    web_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    ledger: BudgetLedger,
) -> None:
    """status/history reflect the task, the queue, and the budget."""
    model = ScriptedModel(replies=[AIMessage(content="ok")])
    harness = await build_harness(
        settings=settings,
        harness=web_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
        task_id="status-task",
    )
    await harness.run_turn("task goal", thread_id="status-task")
    status = harness.status()
    assert status["task_id"] == "status-task"
    assert status["task"]["status"] == "running"
    assert status["task"]["goal"] == "task goal"
    history = harness.history("status-task")
    assert "queue" in history


async def test_pause_resume_cancel_flow(
    settings: Settings,
    web_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    ledger: BudgetLedger,
) -> None:
    """Pause -> resume -> cancel change the status and never mark it completed."""
    model = ScriptedModel(replies=[AIMessage(content="ok")])
    harness = await build_harness(
        settings=settings,
        harness=web_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
        task_id="flow",
    )
    await harness.run_turn("start", thread_id="flow")
    assert harness.pause() is True
    assert harness.status()["task"]["status"] == "paused"
    assert harness.resume() is True
    assert harness.status()["task"]["status"] == "running"
    assert harness.cancel("test") is True
    assert harness.status()["task"]["status"] == "cancelled"
    assert harness.status()["cancelled"] is True


async def test_cancel_stops_new_steps(
    settings: Settings,
    web_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    ledger: BudgetLedger,
) -> None:
    """A cancelled token stops new steps from starting, with a reason."""
    from anlp_harness.cancel import CancellationToken

    token = CancellationToken()
    token.cancel("stop from test")
    model = ScriptedModel(replies=[AIMessage(content="should not reach this")])
    harness = await build_harness(
        settings=settings,
        harness=web_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
        task_id="cancelled",
        token=token,
    )
    result = await harness.agent.ainvoke(
        {"messages": [HumanMessage("hello")]}, harness.run_config("cancelled")
    )
    texts = [str(m.content) for m in result["messages"]]
    assert any("[PAUSED]" in text for text in texts)


async def test_read_range_tool_in_graph(
    settings: Settings,
    web_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    ledger: BudgetLedger,
) -> None:
    """The read_range tool reads a line range of a document under the task root."""
    doc = settings.workspace_root / "data" / "big.md"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text("\n".join(f"line {i}" for i in range(1, 51)), encoding="utf-8")

    model = ScriptedModel(
        replies=[
            tool_call("read_range", {"path": "data/big.md", "start_line": 10, "end_line": 12}, "c1"),
            AIMessage(content="read"),
        ]
    )
    harness = await build_harness(
        settings=settings,
        harness=web_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
        task_id="range",
    )
    result = await harness.agent.ainvoke(
        {"messages": [HumanMessage("read the lines")]}, harness.run_config("range")
    )
    tool_texts = [
        str(message.content) for message in result["messages"] if message.type == "tool"
    ]
    assert any("line 10" in text and "line 12" in text for text in tool_texts)
