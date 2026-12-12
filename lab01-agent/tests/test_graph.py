"""Тест графа агента с детерминированной fake-LLM (без сети).

Проверяем реальный граф LangGraph, реальные инструменты и чекпоинтер: модель
подменяется скриптованным `BaseChatModel`, который выдаёт заранее заданные ходы.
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
    """Модель, отдающая заранее заданные сообщения по очереди."""

    replies: list[BaseMessage]
    cursor: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-test-model"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> BaseChatModel:
        """Игнорировать привязку инструментов (модель уже знает, что вызвать)."""
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        if self.cursor >= len(self.replies):
            raise AssertionError("Неожиданный вызов модели")
        message = self.replies[self.cursor]
        self.cursor += 1
        return ChatResult(generations=[ChatGeneration(message=message)])


def _tool_call(name: str, args: dict[str, Any], call_id: str = "call-1") -> AIMessage:
    """Сообщение модели с вызовом инструмента."""
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


def test_graph_runs_tool_then_finishes(tmp_path: Path) -> None:
    """Граф: модель -> tools -> модель -> конец; результат инструмента в истории."""
    (tmp_path / "input").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "input" / "a.md").write_text("hello\n", encoding="utf-8")

    model = ScriptedModel(
        replies=[
            _tool_call("ls", {"path": "input"}),
            AIMessage(content="Готово: нашёл файл a.md"),
        ]
    )
    graph = build_agent_for_test(model, tmp_path)
    cfg = {"configurable": {"thread_id": "t1"}}
    result = graph.invoke({"messages": [HumanMessage("что в input?")]}, cfg)

    types = [getattr(m, "type", "") for m in result["messages"]]
    assert types[0] == "human"
    assert "tool" in types
    assert result["messages"][-1].content == "Готово: нашёл файл a.md"
    tool_msg = next(m for m in result["messages"] if getattr(m, "type", "") == "tool")
    assert "a.md" in str(tool_msg.content)


def test_graph_history_persists_across_invocations(tmp_path: Path) -> None:
    """История сохраняется между вызовами в рамках одного thread_id."""
    (tmp_path / "input").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "input" / "a.md").write_text("x\n", encoding="utf-8")
    model = ScriptedModel(
        replies=[
            _tool_call("ls", {"path": "input"}),
            AIMessage(content="Первый ответ"),
            AIMessage(content="Второй ответ"),
        ]
    )
    graph = build_agent_for_test(model, tmp_path)
    cfg = {"configurable": {"thread_id": "t2"}}
    graph.invoke({"messages": [HumanMessage("первый")]}, cfg)
    result = graph.invoke({"messages": [HumanMessage("второй")]}, cfg)
    humans = [m for m in result["messages"] if getattr(m, "type", "") == "human"]
    assert len(humans) == 2
    assert result["messages"][-1].content == "Второй ответ"


def build_agent_for_test(model: BaseChatModel, root: Path) -> Any:
    """Собрать граф на fake-модели и инструментах во временном workspace."""
    from langchain.agents import create_agent  # pyright: ignore[reportUnknownVariableType]

    from anlp_agent.catalog import build_catalog_tools

    tools = build_tools(root_override=root)
    tools.extend(build_catalog_tools())
    return create_agent(  # pyright: ignore[reportUnknownVariableType]
        model=model,
        tools=tools,
        system_prompt="Тестовая инструкция",
        checkpointer=InMemorySaver(),
    )
