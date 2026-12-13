"""MCP tool integration (shared infrastructure).

We use the ready-made AeaZer/mcp-elasticsearch server (a native binary over stdio).
It provides writes (`es_document_index`, `es_bulk`, `es_document_update`) and search
(`es_search`); a search-only MCP would not be enough for the labs.

Server quirk: `es_search` puts the hits in `structuredContent` and leaves the text
content as just "Search executed successfully". The adapter forwards only the text
to the model, so an interceptor appends the `structuredContent` JSON to the content
so the model sees the real search results.

The module is parameterized by server name (`server`), so Lab 03 can attach extra
MCP servers without duplicating the client.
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

# Result of an MCP tool call (see langchain_mcp_adapters.interceptors).
ToolCallResult = CallToolResult | ToolMessage | Command[Any]
ToolCallHandler = Callable[[MCPToolCallRequest], Awaitable[ToolCallResult]]


@beartype
def es_mcp_connection(settings: Settings | None = None) -> dict[str, Any]:
    """Describe the stdio connection to the Elasticsearch MCP server."""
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
    """Append `structuredContent` to the text content of an MCP response."""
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
    """Load tools from arbitrary MCP connections.

    `connections` is a dict in `MultiServerMCPClient` format (server name ->
    transport description). For Elasticsearch, use `es_mcp_connection()`.
    """
    client = MultiServerMCPClient(
        connections,
        tool_interceptors=[_expose_structured_content],
    )
    return await client.get_tools()


@beartype
async def load_es_tools(settings: Settings | None = None) -> list[BaseTool]:
    """Load the Elasticsearch MCP tools for passing into an agent."""
    cfg = settings if settings is not None else get_settings()
    return await load_mcp_tools(es_mcp_connection(cfg))
