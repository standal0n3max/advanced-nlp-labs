"""Подключение MCP-инструментов (общая инфраструктура).

Используем готовый сервер AeaZer/mcp-elasticsearch (нативный бинарь, stdio).
Он даёт запись (`es_document_index`, `es_bulk`, `es_document_update`) и поиск
(`es_search`) — этого требует ТЗ (search-only MCP недостаточен).

Особенность сервера: `es_search` кладёт хиты в `structuredContent`, а в текстовый
контент — только «Search executed successfully». Адаптер отдаёт модели лишь текст,
поэтому интерцептор добавляет JSON со `structuredContent` в контент, чтобы модель
видела реальные результаты поиска.

Модуль параметризован именем сервера (`server`), чтобы Lab 03 мог подключить
дополнительные MCP-серверы, не дублируя клиент.
"""

from __future__ import annotations

import json
import os
from collections.abc import Awaitable, Callable
from typing import Any

from beartype import beartype
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.interceptors import MCPToolCallRequest
from langgraph.types import Command
from mcp.types import CallToolResult, TextContent

from anlp_core.config import Settings, get_settings

# Результат вызова MCP-инструмента (см. langchain_mcp_adapters.interceptors).
ToolCallResult = CallToolResult | ToolMessage | Command[Any]
ToolCallHandler = Callable[[MCPToolCallRequest], Awaitable[ToolCallResult]]


@beartype
def es_mcp_connection(settings: Settings | None = None) -> dict[str, Any]:
    """Описание stdio-подключения к MCP-серверу Elasticsearch."""
    cfg = settings if settings is not None else get_settings()
    return {
        "elasticsearch": {
            "command": cfg.mcp_es_command,
            "args": [],
            "transport": "stdio",
            "env": {
                **os.environ,
                "ES_ADDRESSES": cfg.mcp_es_addresses,
                "ES_VERSION": cfg.mcp_es_version,
                "MCP_PROTOCOL": "stdio",
            },
        }
    }


async def _expose_structured_content(
    request: MCPToolCallRequest,
    handler: ToolCallHandler,
) -> ToolCallResult:
    """Добавить `structuredContent` в текстовый контент ответа MCP."""
    result: ToolCallResult = await handler(request)
    if isinstance(result, CallToolResult) and result.structuredContent is not None:
        payload = json.dumps(result.structuredContent, ensure_ascii=False, default=str)
        result.content = [
            *result.content,
            TextContent(type="text", text=payload),
        ]
    return result


@beartype
async def load_mcp_tools(
    connections: dict[str, Any],
) -> list[BaseTool]:
    """Загрузить инструменты произвольных MCP-подключений.

    `connections` — словарь в формате `MultiServerMCPClient` (имя сервера ->
    описание транспорта). Для Elasticsearch используйте `es_mcp_connection()`.
    """
    client = MultiServerMCPClient(
        connections,
        tool_interceptors=[_expose_structured_content],
    )
    return await client.get_tools()


@beartype
async def load_es_tools(settings: Settings | None = None) -> list[BaseTool]:
    """Загрузить MCP-инструменты Elasticsearch для передачи в агент."""
    cfg = settings if settings is not None else get_settings()
    return await load_mcp_tools(es_mcp_connection(cfg))
