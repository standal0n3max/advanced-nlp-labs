"""Общие тестовые помощники Lab 02: детерминированная fake-LLM и лимиты.

`ScriptedModel` — `BaseChatModel`, отдающая заранее заданные сообщения по очереди.
Позволяет проверять реальный граф LangGraph, middleware и бюджет без сети и ключа.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from anlp_harness.budgets import BUDGET_KINDS, BudgetKind

# Тестовые лимиты: все виды с большим запасом, переопределяются явно.
TEST_LIMIT = 1_000_000


def make_limits(**overrides: int) -> dict[BudgetKind, int]:
    """Словарь лимитов для теста: все виды по `TEST_LIMIT`, затем overrides."""
    base: dict[BudgetKind, int] = {kind: TEST_LIMIT for kind in BUDGET_KINDS}
    for kind, value in overrides.items():
        base[kind] = value  # type: ignore[index]
    return base


class ScriptedModel(BaseChatModel):
    """Модель, отдающая заранее заданные сообщения по очереди."""

    replies: list[BaseMessage]
    cursor: int = 0
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-harness-model"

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
            raise AssertionError("Неожиданный вызов модели: сценарий исчерпан")
        message = self.replies[self.cursor]
        self.cursor += 1
        self.calls += 1
        return ChatResult(generations=[ChatGeneration(message=message)])


def tool_call(name: str, args: dict[str, Any], call_id: str = "call-1") -> AIMessage:
    """Сообщение модели с вызовом инструмента."""
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])
