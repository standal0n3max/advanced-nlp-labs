"""Test the agent graph with a deterministic fake LLM (no network).

We exercise the real LangGraph graph, the real tools, and the checkpointer: the
model is replaced by a scripted `BaseChatModel` that returns pre-set turns.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver

from anlp_agent.tools import build_tools


class ScriptedModel(BaseChatModel):
    """A model that returns pre-set messages in order."""

    replies: list[BaseMessage]
    cursor: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-test-model"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> BaseChatModel:
        """Ignore tool binding (the model already knows what to call)."""
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        if self.cursor >= len(self.replies):
            raise AssertionError("unexpected model call")
        message = self.replies[self.cursor]
        self.cursor += 1
        return ChatResult(generations=[ChatGeneration(message=message)])


def _tool_call(name: str, args: dict[str, Any], call_id: str = "call-1") -> AIMessage:
    """A model message with a tool call."""
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


class LoopingModel(BaseChatModel):
    """A model that always asks to call a tool (simulating a loop)."""

    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "looping-test-model"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> BaseChatModel:
        """Ignore tool binding."""
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.calls += 1
        return ChatResult(
            generations=[
                ChatGeneration(
                    message=_tool_call("ls", {"path": "input"}, call_id=f"loop-{self.calls}")
                )
            ]
        )


def test_graph_runs_tool_then_finishes(tmp_path: Path) -> None:
    """Graph: model -> tools -> model -> end; the tool result is in the history."""
    (tmp_path / "input").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "input" / "a.md").write_text("hello\n", encoding="utf-8")

    model = ScriptedModel(
        replies=[
            _tool_call("ls", {"path": "input"}),
            AIMessage(content="Done: found file a.md"),
        ]
    )
    graph = build_agent_for_test(model, tmp_path)
    cfg = {"configurable": {"thread_id": "t1"}}
    result = graph.invoke({"messages": [HumanMessage("what is in input?")]}, cfg)

    types = [getattr(m, "type", "") for m in result["messages"]]
    assert types[0] == "human"
    assert "tool" in types
    assert result["messages"][-1].content == "Done: found file a.md"
    tool_msg = next(m for m in result["messages"] if getattr(m, "type", "") == "tool")
    assert "a.md" in str(tool_msg.content)


def test_graph_history_persists_across_invocations(tmp_path: Path) -> None:
    """History persists across invocations within one thread_id."""
    (tmp_path / "input").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "input" / "a.md").write_text("x\n", encoding="utf-8")
    model = ScriptedModel(
        replies=[
            _tool_call("ls", {"path": "input"}),
            AIMessage(content="First answer"),
            AIMessage(content="Second answer"),
        ]
    )
    graph = build_agent_for_test(model, tmp_path)
    cfg = {"configurable": {"thread_id": "t2"}}
    graph.invoke({"messages": [HumanMessage("first")]}, cfg)
    result = graph.invoke({"messages": [HumanMessage("second")]}, cfg)
    humans = [m for m in result["messages"] if getattr(m, "type", "") == "human"]
    assert len(humans) == 2
    assert result["messages"][-1].content == "Second answer"


def test_graph_model_limit_stops_loop(tmp_path: Path) -> None:
    """A looping agent stops at the model call limit (does not hang)."""
    from langchain.agents.middleware import ModelCallLimitMiddleware

    (tmp_path / "input").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "input" / "a.md").write_text("x\n", encoding="utf-8")

    model = LoopingModel()
    graph = build_agent_for_test(
        model,
        tmp_path,
        middleware=[ModelCallLimitMiddleware(run_limit=3, exit_behavior="end")],
    )
    cfg = {"configurable": {"thread_id": "t3"}}
    result = graph.invoke({"messages": [HumanMessage("loop me")]}, cfg)

    # The model is called exactly as many times as the limit allows, and the graph ends.
    assert model.calls == 3
    last = result["messages"][-1]
    assert "limit" in str(last.content).lower()


async def test_agent_survives_unavailable_mcp(tmp_path: Path) -> None:
    """An unavailable MCP does not break the assembly: the agent is created, the fact is traced."""
    from anlp_core.config import Settings
    from anlp_core.trace import Tracer
    from anlp_agent.agent import build_organizer_agent

    (tmp_path / "input").mkdir()
    (tmp_path / "data").mkdir()
    cfg = Settings(MCP_ES_COMMAND="/nonexistent/mcp-elasticsearch-xyz")
    tracer = Tracer(tmp_path, label="mcp-down")
    model = ScriptedModel(replies=[AIMessage(content="ok")])

    agent = await build_organizer_agent(
        settings=cfg,
        chat_model=model,
        tracer=tracer,
        include_mcp=True,
        workspace_root=tmp_path,
    )
    assert agent is not None
    events = tracer.path.read_text(encoding="utf-8")
    assert "mcp_unavailable" in events


def build_agent_for_test(
    model: BaseChatModel,
    root: Path,
    middleware: list[Any] | None = None,
) -> Any:
    """Build a graph on a fake model and tools in a temporary workspace."""
    from langchain.agents import create_agent  # pyright: ignore[reportUnknownVariableType]

    from anlp_agent.catalog import build_catalog_tools

    tools = build_tools(root_override=root)
    tools.extend(build_catalog_tools())
    return create_agent(  # pyright: ignore[reportUnknownVariableType]
        model=model,
        tools=tools,
        system_prompt="Test instruction",
        checkpointer=InMemorySaver(),
        middleware=middleware or [],
    )
