"""Оценка размера входа и проверка рабочего окна контекста.

Перед каждым вызовом модели считаем полный вход:
`messages + системный промпт + метаданные/текст skills + схемы инструментов +
output_reservation + запас`. Сравниваем с рабочим окном `working_context_limit`
(ниже фактического окна модели). Именно рабочее окно, а не фактическое, заставляет
хук компактификации срабатывать.

Здесь нет middleware — только чистые функции оценки, чтобы их переиспользовали и
`CompactionMiddleware`, и бюджетный middleware, и тесты.
"""

from __future__ import annotations

from collections.abc import Sequence

from beartype import beartype
from langchain_core.messages import BaseMessage
from langchain_core.tools import BaseTool

from anlp_harness.tokens import estimate_input_tokens


class ContextOverflowError(RuntimeError):
    """Вход не влезает в рабочее окно даже после попытки уменьшить."""

    def __init__(self, estimated: int, limit: int) -> None:
        self.estimated = estimated
        self.limit = limit
        super().__init__(
            f"Оценка входа {estimated} токенов превышает рабочее окно {limit}"
        )


@beartype
def estimate_request_tokens(
    *,
    messages: Sequence[BaseMessage],
    system_prompt: str,
    skills_text: str = "",
    tools: Sequence[BaseTool] = (),
    output_reservation: int = 0,
    margin_ratio: float = 0.0,
) -> int:
    """Полная оценка токенов одного запроса к модели (см. `tokens.estimate_input_tokens`)."""
    return estimate_input_tokens(
        messages=messages,
        system_prompt=system_prompt,
        skills_text=skills_text,
        tools=tools,
        output_reservation=output_reservation,
        margin_ratio=margin_ratio,
    )


@beartype
def fits_working_window(
    *,
    estimated_tokens: int,
    working_context_limit: int,
) -> bool:
    """Влезает ли оценка входа в рабочее окно."""
    return estimated_tokens <= working_context_limit


@beartype
def needs_compaction(
    *,
    messages: Sequence[BaseMessage],
    system_prompt: str,
    skills_text: str,
    tools: Sequence[BaseTool],
    working_context_limit: int,
    output_reservation: int,
    margin_ratio: float,
) -> bool:
    """Нужна ли компактификация перед вызовом модели."""
    estimated = estimate_request_tokens(
        messages=messages,
        system_prompt=system_prompt,
        skills_text=skills_text,
        tools=tools,
        output_reservation=output_reservation,
        margin_ratio=margin_ratio,
    )
    return not fits_working_window(
        estimated_tokens=estimated, working_context_limit=working_context_limit
    )


@beartype
def context_report(
    *,
    messages: Sequence[BaseMessage],
    system_prompt: str,
    skills_text: str,
    tools: Sequence[BaseTool],
    working_context_limit: int,
    output_reservation: int,
    margin_ratio: float,
) -> dict[str, int | bool]:
    """Диагностический отчёт по контексту (для логов и трейсов)."""
    estimated = estimate_request_tokens(
        messages=messages,
        system_prompt=system_prompt,
        skills_text=skills_text,
        tools=tools,
        output_reservation=output_reservation,
        margin_ratio=margin_ratio,
    )
    return {
        "estimated_input_tokens": estimated,
        "working_context_limit": working_context_limit,
        "output_reservation": output_reservation,
        "fits": fits_working_window(
            estimated_tokens=estimated, working_context_limit=working_context_limit
        ),
    }
