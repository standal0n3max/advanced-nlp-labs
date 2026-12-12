"""Сборка агента: prebuilt LangGraph ReAct (`create_agent`) — общий каркас.

Свой цикл не пишем: узлы, рёбра и маршрутизацию берём из библиотеки. Здесь живёт
lab-агностичная сборка: набор инструментов, системный промпт, дефолтные
middleware (лимиты вызовов + трейсинг) и опциональное подключение MCP.

Конкретные лабы передают свои инструменты/промпт/middleware и вызывают `build_agent`.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from beartype import beartype
from langchain.agents import create_agent  # pyright: ignore[reportUnknownVariableType]
from langchain.agents.middleware import (
    AgentMiddleware,
    ModelCallLimitMiddleware,
    ToolCallLimitMiddleware,
    ToolCallRequest,
)
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import ToolMessage
from langgraph.checkpoint.base import BaseCheckpointSaver

from anlp_core.config import Settings, get_settings
from anlp_core.llm import build_chat_model
from anlp_core.mcp import es_mcp_connection, load_mcp_tools
from anlp_core.trace import Tracer


class TraceMiddleware(AgentMiddleware):
    """Пишет вызовы инструментов и их результаты в JSONL-трейс."""

    def __init__(self, tracer: Tracer) -> None:
        self.tracer = tracer

    async def awrap_tool_call(self, request: ToolCallRequest, handler: Any) -> Any:
        """Обернуть вызов инструмента и записать его в трейс."""
        call = request.tool_call
        call_id = call.get("id") or ""
        self.tracer.tool_call(call["name"], call.get("args", {}), call_id)
        result = await handler(request)
        if isinstance(result, ToolMessage):
            self.tracer.tool_result(call["name"], call_id, str(result.content))
        return result


@beartype
def default_middleware(
    *,
    tracer: Tracer | None = None,
    run_tool_limit: int = 60,
    thread_tool_limit: int = 200,
    run_model_limit: int = 30,
) -> list[Any]:
    """Дефолтные middleware: лимиты вызовов инструментов/модели и трейсинг."""
    middleware: list[Any] = [
        ToolCallLimitMiddleware(run_limit=run_tool_limit, thread_limit=thread_tool_limit),
        ModelCallLimitMiddleware(run_limit=run_model_limit),
    ]
    if tracer is not None:
        middleware.append(TraceMiddleware(tracer))
    return middleware


@beartype
async def build_agent(
    *,
    system_prompt: str,
    tools: list[Any],
    settings: Settings | None = None,
    chat_model: BaseChatModel | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    tracer: Tracer | None = None,
    middleware: Sequence[Any] | None = None,
    include_mcp: bool = False,
    mcp_connections: dict[str, Any] | None = None,
    default_limits: bool = True,
) -> Any:
    """Собрать ReAct-агента с переданными инструментами и middleware.

    - `tools` — обязательный список инструментов лабы (файловые, каталог, skills).
    - `middleware` — дополнительные middleware лабы; дефолтные (лимиты + трейсинг)
      добавляются в конец, если `default_limits=True`.
    - `include_mcp=True` подключает MCP-инструменты по `mcp_connections`
      (по умолчанию — Elasticsearch). Недоступный MCP не роняет сборку.
    """
    cfg = settings if settings is not None else get_settings()
    model = chat_model if chat_model is not None else build_chat_model(cfg)

    all_tools: list[Any] = list(tools)
    if include_mcp:
        connections = mcp_connections if mcp_connections is not None else es_mcp_connection(cfg)
        try:
            all_tools.extend(await load_mcp_tools(connections))
        except Exception as exc:  # noqa: BLE001 - недоступный MCP не должен ронять агента
            # ТЗ: при недоступном MCP/Elasticsearch организация файлов продолжается,
            # но индексация не считается успешной. Инструментов ES просто нет —
            # модели нечем пометить документ как indexed.
            import logging

            logging.getLogger(__name__).warning(
                "MCP-инструменты недоступны: %s", exc
            )
            if tracer is not None:
                tracer.event("mcp_unavailable", error=str(exc))

    chain: list[Any] = list(middleware) if middleware is not None else []
    if default_limits:
        chain.extend(default_middleware(tracer=tracer))

    return create_agent(
        model=model,
        tools=all_tools,
        system_prompt=system_prompt,
        checkpointer=checkpointer,
        middleware=chain,
    )
