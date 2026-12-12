"""Подсчёт токенов: приблизительная оценка + реконсиляция по `usage_metadata`.

Метод подсчёта (фиксируем в README):
- вход оцениваем `count_tokens_approximately` (≈4 символа на токен + накладные
  на сообщение; для AI-сообщений учитываются tool_calls, для tool-сообщений — id);
- после ответа модели берём фактические `usage_metadata.input_tokens`/`output_tokens`
  и реконсилируем бюджет (резерв -> факт).

Фактическое окно модели: `deepseek/deepseek-v4.1-flash` = 1 048 576 токенов.
"""

from __future__ import annotations

from typing import cast
from collections.abc import Iterable, Mapping, Sequence

from beartype import beartype
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, RemoveMessage
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.tools import BaseTool


@beartype
def count_message_tokens(messages: Iterable[BaseMessage]) -> int:
    """Приблизительно посчитать токены списка сообщений.

    `RemoveMessage` — служебная директива удаления, а не контент: исключаем её из
    подсчёта (иначе `count_tokens_approximately` падает на неизвестном типе).
    """
    real = [message for message in messages if not isinstance(message, RemoveMessage)]
    return count_tokens_approximately(real)


@beartype
def count_text_tokens(text: str) -> int:
    """Приблизительно посчитать токены одного текста (системный промпт, skill)."""
    if not text:
        return 0
    return count_tokens_approximately([HumanMessage(content=text)])


@beartype
def count_tool_schema_tokens(tools: Sequence[BaseTool]) -> int:
    """Приблизительно посчитать токены JSON-схем инструментов."""
    if not tools:
        return 0
    return count_tokens_approximately([], tools=list(tools))


@beartype
def usage_from_message(message: BaseMessage) -> tuple[int, int] | None:
    """Вернуть (input_tokens, output_tokens) из `usage_metadata` AI-сообщения.

    `None`, если модель не сообщила usage (тогда реконсиляция не выполняется и
    остаётся консервативный резерв).
    """
    if not isinstance(message, AIMessage):
        return None
    usage = message.usage_metadata
    if not usage:
        return None
    return int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0))


@beartype
def estimate_input_tokens(
    *,
    messages: Iterable[BaseMessage],
    system_prompt: str,
    skills_text: str = "",
    tools: Sequence[BaseTool] = (),
    output_reservation: int = 0,
    margin_ratio: float = 0.0,
) -> int:
    """Полная оценка входа: messages + системный промпт + skills + схемы + резерв + запас.

    Это единая точка оценки размера запроса к модели: её используют и оценка
    контекста (`context.py`), и компактификация (`compaction.py`).
    """
    base = count_message_tokens(messages)
    base += count_text_tokens(system_prompt)
    base += count_text_tokens(skills_text)
    base += count_tool_schema_tokens(tools)
    base += output_reservation
    if margin_ratio > 0:
        base += int(base * margin_ratio)
    return base


@beartype
def model_profile_window(model: BaseChatModel) -> int | None:
    """Попытаться узнать фактическое окно модели из её профиля (если доступно)."""
    profile: object = getattr(model, "profile", None)
    if not isinstance(profile, Mapping):
        return None
    typed_profile = cast("Mapping[str, object]", profile)
    value: object = typed_profile.get("max_input_tokens")
    return int(value) if isinstance(value, int) else None
