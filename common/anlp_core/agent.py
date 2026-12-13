"""Agent assembly: the prebuilt LangGraph ReAct (`create_agent`) as the shared frame.

We do not write our own loop: the nodes, edges, and routing come from the library.
This module holds the lab-agnostic assembly: the tool set, the system prompt, the
default middleware (call limits + tracing), and optional MCP integration.

Individual labs pass their own tools/prompt/middleware and call `build_agent`.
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
    """Writes tool calls and their results to the JSONL trace."""

    def __init__(self, tracer: Tracer) -> None:
        self.tracer = tracer

    async def awrap_tool_call(self, request: ToolCallRequest, handler: Any) -> Any:
        """Wrap a tool call and record it in the trace."""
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
    """Default middleware: tool/model call limits and tracing."""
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
    """Assemble a ReAct agent with the supplied tools and middleware.

    - `tools` is the mandatory list of the lab's tools (file, catalog, skills).
    - `middleware` holds the lab's extra middleware; the defaults (limits +
      tracing) are appended at the end when `default_limits=True`.
    - `include_mcp=True` attaches MCP tools from `mcp_connections`
      (Elasticsearch by default). An unavailable MCP does not break the assembly.
    """
    cfg = settings if settings is not None else get_settings()
    model = chat_model if chat_model is not None else build_chat_model(cfg)

    all_tools: list[Any] = list(tools)
    if include_mcp:
        connections = mcp_connections if mcp_connections is not None else es_mcp_connection(cfg)
        try:
            all_tools.extend(await load_mcp_tools(connections))
        except Exception as exc:  # noqa: BLE001 - an unavailable MCP must not break the agent
            # When MCP/Elasticsearch is unavailable, file organization still
            # proceeds, but indexing is not marked successful. The ES tools are
            # simply absent, so the model has no way to mark a document as indexed.
            import logging

            logging.getLogger(__name__).warning(
                "MCP tools unavailable: %s", exc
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
