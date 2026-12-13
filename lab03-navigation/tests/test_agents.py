"""The main agent and blocking delegation to the deep/exhaustive subagents.

Checked against a deterministic `DispatchModel` (no network):
- the tool sets of main/deep/exhaustive;
- the natural-language task and the subagent's **separate context**;
- the delegate's structured response and the parent-budget charge;
- exhaustive delegation with scope coverage and no top-k/vector in the trace.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from anlp_core.config import Settings
from anlp_core.trace import Tracer
from anlp_harness.config import HarnessSettings
from anlp_harness.harness import tools_from_agent
from anlp_nav.agents import (
    NavStack,
    build_exhaustive_agent,
    build_main_agent,
)
from anlp_nav.config import CORPUS_ID, nav_settings
from anlp_nav.levels import build_corpus_levels
from anlp_nav.search_tools import MemoryBackend

from . import seed_corpus
from .helpers import DispatchModel, tool_call

MAIN_MARKER = "You are the main navigation-search agent"
DEEP_MARKER = "You are the deep subagent"
EXHAUSTIVE_MARKER = "You are the exhaustive subagent"


def _stack(
    tmp_path: Path, model: DispatchModel, *, tracer: Tracer | None = None
) -> NavStack:
    """Build the corpus, the MemoryBackend, and a `NavStack` with a shared budget/checkpointer."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    levels = build_corpus_levels(data_dir, CORPUS_ID)
    nav = nav_settings(base=Settings(ANLP_LAB_ROOT=tmp_path))
    hs = HarnessSettings(
        ARTIFACTS_DIR=str(tmp_path / "artifacts"),
        BUDGET_STEPS=200,
        BUDGET_TOOL_CALLS=200,
        BUDGET_LLM_INPUT_TOKENS=10**9,
        BUDGET_LLM_OUTPUT_TOKENS=10**9,
    )
    return NavStack(
        nav=nav,
        backend=MemoryBackend(levels),
        chat_model=model,
        checkpointer=InMemorySaver(),
        tracer=tracer,
        harness_settings=hs,
        task_id="main",
        runtime_override=tmp_path / "runtime",
    )


def _names(tools: list[Any]) -> set[str]:
    """The tool names."""
    return {str(tool.name) for tool in tools}


def _deep_context(model: DispatchModel) -> str:
    """The joined context of the deep subagent's first call."""
    for messages in model.seen:
        joined = "\n".join(messages)
        if joined.startswith(DEEP_MARKER):
            return joined
    raise AssertionError("Deep subagent context not found")


async def test_main_agent_has_all_tools_and_delegation(tmp_path: Path) -> None:
    """main receives the six combinations + navigation + both delegates."""
    model = DispatchModel(routes={MAIN_MARKER: [AIMessage(content="ok")]})
    stack = _stack(tmp_path, model)
    main = await build_main_agent(stack)
    names = _names(tools_from_agent(main.agent))
    assert {
        "full_text_search",
        "grep_search",
        "vector_search",
        "l0_list",
        "l1_structure",
        "l2_read",
        "l2_list_sections",
        "delegate_deep",
        "delegate_exhaustive",
    } <= names


async def test_exhaustive_agent_has_no_vector_and_scan_tool(tmp_path: Path) -> None:
    """exhaustive gets no vector search, but does get `exhaustive_scan`."""
    model = DispatchModel(routes={EXHAUSTIVE_MARKER: [AIMessage(content="ok")]})
    stack = _stack(tmp_path, model)
    exhaustive = await build_exhaustive_agent(stack, task_id="main:exhaustive")
    names = _names(tools_from_agent(exhaustive.agent))
    assert "vector_search" not in names
    assert "exhaustive_scan" in names
    assert {"full_text_search", "grep_search", "l0_list", "l1_structure", "l2_read"} <= names


async def test_delegate_deep_uses_separate_context(tmp_path: Path) -> None:
    """The delegate passes the task text and gets a **separate** context."""
    model = DispatchModel(
        routes={
            MAIN_MARKER: [
                tool_call("delegate_deep", {"task": "research the replication quorum"}, "d1"),
                AIMessage(content="Result: the quorum requires a majority."),
            ],
            DEEP_MARKER: [
                tool_call("grep_search", {"level": "l2", "substring": "FACT-CONTROL"}, "g1"),
                AIMessage(content="The quorum requires a strict majority. fragment_id: abc"),
            ],
        }
    )
    stack = _stack(tmp_path, model)
    main = await build_main_agent(stack)
    result = await main.run_turn("a complex question about the quorum", thread_id="main-thread")

    deep_context = _deep_context(model)
    # The task text reached the delegate; the main user context did NOT leak inside.
    assert "research the replication quorum" in deep_context
    assert "a complex question about the quorum" not in deep_context
    # The main agent's final message builds on the subagent's output.
    last = result["messages"][-1]
    assert "quorum" in str(last.content).lower()
    # The subagent's spend is charged to the parent budget (one shared ledger).
    assert stack.ledger is not None
    assert stack.ledger.spent("steps") > 0
    assert stack.ledger.snapshot()["tool_calls"]["reserved"] > 0


async def test_delegate_deep_returns_structured_payload(tmp_path: Path) -> None:
    """The delegate response is structured JSON with evidence_refs and usage."""
    model = DispatchModel(
        routes={
            MAIN_MARKER: [
                tool_call("delegate_deep", {"task": "research the quorum"}, "d1"),
                AIMessage(content="done"),
            ],
            DEEP_MARKER: [
                tool_call("l2_read", {"fragment_id": "probe", "radius": 0}, "g1"),
                AIMessage(content='Conclusion with a reference {"fragment_id": "frag-1"}'),
            ],
        }
    )
    stack = _stack(tmp_path, model)
    main = await build_main_agent(stack)
    result = await main.run_turn("question", thread_id="t-payload")

    tool_messages = [m for m in result["messages"] if getattr(m, "type", "") == "tool"]
    payload = json.loads(str(tool_messages[0].content))
    assert payload["ok"] is True
    assert payload["status"] == "completed"
    assert "conclusions" in payload
    assert payload["usage"]["steps"] > 0
    assert any("fragment_id" in ref for ref in payload["evidence_refs"])
    assert payload["evidence_refs"][0]["fragment_id"] == "frag-1"


async def test_delegate_exhaustive_covers_scope(tmp_path: Path) -> None:
    """Exhaustive delegation covers the scope and returns covered/uncovered."""
    tracer = Tracer(tmp_path, label="exhaustive-cov")
    model = DispatchModel(
        routes={
            MAIN_MARKER: [
                tool_call(
                    "delegate_exhaustive",
                    {"task": "scan all documents about storage", "scope": "storage"},
                    "e1",
                ),
                AIMessage(content="Done: storage covered."),
            ],
            EXHAUSTIVE_MARKER: [
                tool_call(
                    "exhaustive_scan",
                    {"query": "FACT-CONTROL", "scope": "storage"},
                    "s1",
                ),
                AIMessage(content="Storage control facts found."),
            ],
        }
    )
    stack = _stack(tmp_path, model, tracer=tracer)
    main = await build_main_agent(stack)
    result = await main.run_turn("find all facts about storage", thread_id="t-exh")

    tool_messages = [m for m in result["messages"] if getattr(m, "type", "") == "tool"]
    payload = json.loads(str(tool_messages[0].content))
    assert payload["status"] == "completed"
    assert payload["coverage"]["documents_total"] == 8
    assert payload["coverage"]["documents_covered"] == 8
    assert payload["uncovered"] == []

    # The trace has no vector search, but does have the full scan.
    events = tracer.path.read_text(encoding="utf-8")
    assert "exhaustive_scan" in events
    assert "vector_search" not in events


async def test_delegate_exhaustive_records_task_text_in_trace(tmp_path: Path) -> None:
    """The trace shows the natural-language delegation task."""
    tracer = Tracer(tmp_path, label="exhaustive-task")
    model = DispatchModel(
        routes={
            MAIN_MARKER: [
                tool_call(
                    "delegate_exhaustive",
                    {"task": "list the storage limitations", "scope": "storage"},
                    "e1",
                ),
                AIMessage(content="ok"),
            ],
            EXHAUSTIVE_MARKER: [
                tool_call("exhaustive_scan", {"query": "FACT-CONTROL", "scope": "storage"}, "s1"),
                AIMessage(content="done"),
            ],
        }
    )
    stack = _stack(tmp_path, model, tracer=tracer)
    main = await build_main_agent(stack)
    await main.run_turn("list the limitations", thread_id="t-task")

    events = tracer.path.read_text(encoding="utf-8")
    assert "list the storage limitations" in events
    assert "delegate_exhaustive" in events


async def test_delegate_exhaustive_partial_then_resume(tmp_path: Path) -> None:
    """A small delegate budget yields partial; a repeat with resume=True finishes the scan."""
    model = DispatchModel(
        routes={
            MAIN_MARKER: [
                tool_call(
                    "delegate_exhaustive",
                    {"task": "scan storage", "scope": "storage", "max_fragments": 5},
                    "e1",
                ),
                tool_call(
                    "delegate_exhaustive",
                    {"task": "continue the storage scan", "scope": "storage", "resume": True},
                    "e2",
                ),
                AIMessage(content="done"),
            ],
            EXHAUSTIVE_MARKER: [
                tool_call(
                    "exhaustive_scan",
                    {"query": "FACT-CONTROL", "scope": "storage", "max_fragments": 5},
                    "s1",
                ),
                AIMessage(content="partial"),
                tool_call(
                    "exhaustive_scan",
                    {"query": "FACT-CONTROL", "scope": "storage", "resume": True},
                    "s2",
                ),
                AIMessage(content="complete"),
            ],
        }
    )
    stack = _stack(tmp_path, model)
    main = await build_main_agent(stack)
    result = await main.run_turn("find all facts about storage", thread_id="t-resume")

    tool_messages = [m for m in result["messages"] if getattr(m, "type", "") == "tool"]
    first = json.loads(str(tool_messages[0].content))
    second = json.loads(str(tool_messages[1].content))
    assert first["status"] == "partial"
    assert first["coverage"]["fragments_covered"] == 5
    assert second["status"] == "completed"
    assert second["coverage"]["fragments_covered"] == second["coverage"]["fragments_total"]
    assert second["uncovered"] == []
