"""Контроль вывода инструментов: лимит на результат и агрегат за шаг.

ТЗ Lab 02 («Tool output size»): оборачиваем файловые, веб- и MCP-инструменты.
Если результат больше лимита — сохраняем полный вывод в артефакт и возвращаем
модели bounded excerpt + `artifact_id` + способ дочитать. Агрегат результатов
одного шага тоже ограничен: даже если каждый результат влезает по отдельности,
их сумма не должна переполнять вход модели.

`OutputGuard` — middleware (`awrap_tool_call`). Полный вывод не теряется — он
доступен через `read_artifact`.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, cast

from beartype import beartype
from langchain.agents.middleware import AgentMiddleware, ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.types import Command

from anlp_harness.artifacts import ArtifactStore


def _text_of(content: Any) -> str:
    """Привести содержимое ToolMessage к строке."""
    if isinstance(content, str):
        return content
    return json.dumps(content, ensure_ascii=False, default=str)


@beartype
@beartype
def _tool_name(request: ToolCallRequest) -> str:
    """Имя инструмента из запроса (или `tool` по умолчанию)."""
    return str(request.tool_call.get("name", "tool"))


class OutputGuard(AgentMiddleware):
    """Middleware: ограничивает размер результата и агрегат за шаг.

    - `max_result_chars` — максимум символов на один результат инструмента;
    - `max_step_chars` — максимум суммарных символов результатов одного шага модели.

    Крупные результаты уходят в артефакт; модель получает excerpt + ссылку.
    Агрегат учитывает и MCP-инструменты (они проходят через тот же хук).
    """

    def __init__(
        self,
        artifacts: ArtifactStore,
        *,
        max_result_chars: int,
        max_step_chars: int,
    ) -> None:
        self.artifacts = artifacts
        self.max_result_chars = max_result_chars
        self.max_step_chars = max_step_chars
        self._step_output_chars = 0

    @beartype
    def reset_step(self) -> None:
        """Сбросить агрегат шага (вызывается из `before_model`)."""
        self._step_output_chars = 0

    def _bound(self, name: str, text: str) -> str:
        """Ограничить результат: при превышении — сохранить в артефакт."""
        if len(text) <= self.max_result_chars:
            return text
        artifact = self.artifacts.save(text, source_tool=name)
        excerpt = text[: self.max_result_chars]
        payload: dict[str, Any] = {
            "truncated": True,
            "note": "Полный вывод сохранён в артефакт; дочитать через read_artifact.",
            "artifact_id": artifact.artifact_id,
            "bytes": artifact.bytes,
            "sha256": artifact.sha256,
            "excerpt": excerpt,
        }
        return json.dumps(payload, ensure_ascii=False)

    def _bound_aggregate(self, name: str, text: str) -> str:
        """Учесть агрегат шага; при превышении обрезать и пометить."""
        self._step_output_chars += len(text)
        if self._step_output_chars <= self.max_step_chars:
            return text
        artifact = self.artifacts.save(text, source_tool=f"{name}:step-aggregate")
        payload: dict[str, Any] = {
            "truncated": True,
            "reason": "aggregate_step_limit",
            "note": (
                "Агрегат выводов за шаг превысил лимит; полный результат в артефакте."
            ),
            "artifact_id": artifact.artifact_id,
            "step_output_chars": self._step_output_chars,
            "max_step_chars": self.max_step_chars,
        }
        return json.dumps(payload, ensure_ascii=False)

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        """Синхронная обёртка (не используется в async-графе)."""
        result = handler(request)
        return self.apply_limits(_tool_name(request), result)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """Асинхронная обёртка: ограничить результат и агрегат шага."""
        result = await handler(request)
        return self.apply_limits(_tool_name(request), result)

    @beartype
    def apply_limits(
        self, name: str, result: ToolMessage | Command[Any]
    ) -> ToolMessage | Command[Any]:
        """Применить лимиты к результату инструмента `name`."""
        if isinstance(result, ToolMessage):
            text = _text_of(result.content)
            bounded = self._bound_aggregate(name, self._bound(name, text))
            if bounded == text:
                return result
            return result.model_copy(update={"content": bounded})
        # Command (например, subagent task): ограничиваем ToolMessage внутри update.
        update = result.update
        if isinstance(update, Mapping):
            new_update: dict[str, Any] = dict(cast("Mapping[str, Any]", update))
            messages = new_update.get("messages", [])
            if isinstance(messages, list):
                typed_messages = cast("list[object]", messages)
                new_messages: list[Any] = []
                for message in typed_messages:
                    if isinstance(message, ToolMessage):
                        text = _text_of(message.content)
                        bounded = self._bound_aggregate(name, self._bound(name, text))
                        new_messages.append(
                            message
                            if bounded == text
                            else message.model_copy(update={"content": bounded})
                        )
                    else:
                        new_messages.append(message)
                new_update["messages"] = new_messages
                return Command(update=new_update)
        return result
