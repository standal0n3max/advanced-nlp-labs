"""Тестовые помощники Lab 03: детерминированные fake-LLM для M4/M5.

`ScriptedModel` — модель, отдающая заранее заданные сообщения по очереди (как в Lab 02).

`DispatchModel` — модель, выбирающая очередь ответов по системному промпту: у каждого
агента (main/deep/exhaustive) свой промпт, поэтому один экземпляр может обслуживать
граф вместе с вложенными субагентами без перемешивания сценариев. Модель также
запоминает полученные контексты (`seen`), чтобы проверять «отдельный контекст»
делегирования.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult


class ScriptedModel(BaseChatModel):
    """Модель, отдающая заранее заданные сообщения по очереди."""

    replies: list[BaseMessage]
    cursor: int = 0
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-lab03-model"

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


class DispatchModel(BaseChatModel):
    """Модель с очередями ответов по маркеру системного промпта агента."""

    routes: dict[str, list[BaseMessage]]
    cursors: dict[str, int] = {}
    seen: list[list[str]] = []
    calls: dict[str, int] = {}

    @property
    def _llm_type(self) -> str:
        return "dispatch-lab03-model"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> BaseChatModel:
        """Игнорировать привязку инструментов."""
        return self

    def _route(self, messages: list[BaseMessage]) -> str:
        """Определить агента по системному промпту среди сообщений."""
        joined = "\n".join(
            message.content if isinstance(message.content, str) else str(message.content)
            for message in messages
        )
        for key in self.routes:
            if key in joined:
                return key
        raise AssertionError(f"Не удалось определить агента по промпту: {joined[:200]}")

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        key = self._route(messages)
        self.seen.append(
            [
                message.content if isinstance(message.content, str) else str(message.content)
                for message in messages
            ]
        )
        self.calls[key] = self.calls.get(key, 0) + 1
        cursor = self.cursors.get(key, 0)
        queue = self.routes[key]
        if cursor >= len(queue):
            raise AssertionError(f"Сценарий исчерпан для агента: {key}")
        self.cursors[key] = cursor + 1
        return ChatResult(generations=[ChatGeneration(message=queue[cursor])])


def tool_call(name: str, args: dict[str, Any], call_id: str = "call-1") -> AIMessage:
    """Сообщение модели с вызовом инструмента."""
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


__all__ = ["DispatchModel", "ScriptedModel", "tool_call"]
