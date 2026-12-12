"""Сборка агента: prebuilt LangGraph ReAct (`create_agent`) + 8 файловых
инструментов + `load_skill` + MCP-инструменты Elasticsearch.

Свой цикл не пишем: узлы, рёбра и маршрутизацию берём из библиотеки. Лимиты
исполнения настраиваем middleware-ом, трейсинг — опциональным middleware.
"""

from __future__ import annotations

import logging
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
from anlp_core.trace import Tracer

from .catalog import build_catalog_tools
from .mcp import load_es_tools
from .prompt import build_system_prompt
from .skills import build_skill_tool, skills_metadata
from .tools import build_tools

logger = logging.getLogger(__name__)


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
async def build_agent(
    *,
    settings: Settings | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    chat_model: BaseChatModel | None = None,
    tracer: Tracer | None = None,
    include_mcp: bool = True,
) -> Any:
    """Собрать ReAct-агента со всеми инструментами.

    `include_mcp=False` позволяет собирать агента без запуска MCP-сервера
    (используется в тестах и при недоступном Elasticsearch).
    """
    cfg = settings if settings is not None else get_settings()
    model = chat_model if chat_model is not None else build_chat_model(cfg)

    tools: list[Any] = build_tools(cfg)
    tools.append(build_skill_tool(cfg))
    tools.extend(build_catalog_tools(cfg))
    if include_mcp:
        try:
            tools.extend(await load_es_tools(cfg))
        except Exception as exc:  # noqa: BLE001 - недоступный MCP не должен ронять агента
            # ТЗ: при недоступном MCP/Elasticsearch организация файлов продолжается,
            # но индексация не считается успешной. Инструментов ES просто нет —
            # модели нечем пометить документ как indexed.
            logger.warning("MCP-инструменты Elasticsearch недоступны: %s", exc)
            if tracer is not None:
                tracer.event("mcp_unavailable", error=str(exc))

    middleware: list[Any] = [
        ToolCallLimitMiddleware(run_limit=60, thread_limit=200),
        ModelCallLimitMiddleware(run_limit=30),
    ]
    if tracer is not None:
        middleware.append(TraceMiddleware(tracer))

    return create_agent(
        model=model,
        tools=tools,
        system_prompt=build_system_prompt(cfg, skills_metadata=skills_metadata(cfg)),
        checkpointer=checkpointer,
        middleware=middleware,
    )
