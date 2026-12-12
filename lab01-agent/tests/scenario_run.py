"""Сквозной сценарий Lab 01: организация, move, индексация, поиск.

Запускается вручную (требует OpenRouter + Elasticsearch + MCP-сервер). Пишет трейс
в traces/. Не является частью unit-тестов.
"""

from __future__ import annotations

import asyncio
import sys
from typing import Any, cast

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from anlp_core.config import settings_for_lab
from anlp_core.trace import Tracer
from anlp_agent.agent import build_organizer_agent


async def run(prompts: list[str], *, thread: str, label: str, no_mcp: bool = False) -> None:
    """Прогнать последовательность запросов в одном диалоге."""
    cfg = settings_for_lab("lab01-agent")
    cfg.runtime_dir.mkdir(parents=True, exist_ok=True)
    tracer = Tracer(cfg.traces_dir, label=label)
    config: dict[str, Any] = {"configurable": {"thread_id": thread}, "recursion_limit": 80}
    async with AsyncSqliteSaver.from_conn_string(str(cfg.runtime_dir / "agent.sqlite")) as saver:
        await saver.setup()
        agent: Any = await build_organizer_agent(
            settings=cfg, checkpointer=saver, tracer=tracer, include_mcp=not no_mcp
        )
        for prompt in prompts:
            tracer.message("user", prompt)
            print(f"\nyou> {prompt}")
            final_content = ""
            async for update in agent.astream(
                {"messages": [HumanMessage(prompt)]}, config, stream_mode="updates"
            ):
                for node, delta in update.items():
                    tracer.graph_transition(node)
                    if isinstance(delta, dict):
                        delta_map = cast(dict[str, Any], delta)
                        messages = cast(list[Any], delta_map.get("messages", []))
                        for message in messages:
                            content: str = str(getattr(message, "content", ""))
                            if content:
                                final_content = content
            if final_content:
                tracer.message("agent", final_content)
                print(f"agent> {final_content}")
    print(f"\nТрейс: {tracer.path}")


if __name__ == "__main__":
    label = sys.argv[1] if len(sys.argv) > 1 else "scenario"
    no_mcp = "--no-mcp" in sys.argv
    prompts = [line for line in sys.stdin.read().splitlines() if line.strip()]
    asyncio.run(run(prompts, thread=label, label=label, no_mcp=no_mcp))
