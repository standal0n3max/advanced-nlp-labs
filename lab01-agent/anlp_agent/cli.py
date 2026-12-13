"""Asynchronous conversational CLI for the organizer agent.

The MCP tools are asynchronous, so the CLI is built on asyncio and `agent.ainvoke`.
History is persisted through `AsyncSqliteSaver` (thread_id), so the context survives
between process runs.

Commands: ask, chat, state, history, graph, exit.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from typing import Any, cast

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from anlp_core.config import Settings, settings_for_lab
from anlp_core.trace import Tracer

from .agent import build_organizer_agent

EXIT_WORDS = {"/quit", "/exit", "exit", "quit"}


def _build_parser() -> argparse.ArgumentParser:
    """Parse the command-line arguments."""
    parser = argparse.ArgumentParser(prog="anlp-agent", description="Lab 01 — organizer agent")
    parser.add_argument("--thread", default="demo", help="Conversation ID (history by it)")
    parser.add_argument("--label", default="session", help="Trace file label")
    parser.add_argument("--no-mcp", action="store_true", help="Do not attach MCP (debug)")
    parser.add_argument("--no-trace", action="store_true", help="Do not write a JSONL trace")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ask", help="A single request").add_argument("text", help="Request text")
    sub.add_parser("chat", help="Interactive conversation")
    sub.add_parser("state", help="Current graph state")
    sub.add_parser("history", help="State history")
    sub.add_parser("graph", help="Graph diagram (mermaid)")
    return parser


def _dump(value: Any) -> str:
    """Serialize a value into readable JSON."""
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


async def _run_turn(
    agent: Any,
    config: dict[str, Any],
    payload: dict[str, Any] | None,
    tracer: Tracer | None,
) -> None:
    """Run one turn, record the graph node transitions, and print the answer."""
    final_content = ""
    async for update in agent.astream(payload, config, stream_mode="updates"):
        for node, delta in update.items():
            if tracer is not None:
                tracer.graph_transition(node)
            if isinstance(delta, dict):
                delta_map = cast(dict[str, Any], delta)
                messages = cast(list[Any], delta_map.get("messages", []))
                for message in messages:
                    content = getattr(message, "content", "")
                    if content:
                        final_content = str(content)
    if final_content:
        print(f"agent> {final_content}")
        if tracer is not None:
            tracer.message("agent", final_content)


async def _async_main(args: argparse.Namespace) -> None:
    """The main asynchronous CLI logic."""
    cfg: Settings = settings_for_lab("lab01-agent")
    cfg.runtime_dir.mkdir(parents=True, exist_ok=True)
    db_path = cfg.runtime_dir / "agent.sqlite"

    tracer: Tracer | None = None
    if not args.no_trace:
        tracer = Tracer(cfg.traces_dir, label=args.label)

    config: dict[str, Any] = {
        "configurable": {"thread_id": args.thread},
        "recursion_limit": 80,
    }

    async with AsyncSqliteSaver.from_conn_string(str(db_path)) as saver:
        await saver.setup()
        agent = await build_organizer_agent(
            settings=cfg,
            checkpointer=saver,
            tracer=tracer,
            include_mcp=not args.no_mcp,
        )

        if args.cmd == "graph":
            print(agent.get_graph().draw_mermaid())
            return

        if args.cmd == "state":
            snapshot = await agent.aget_state(config)
            print(
                _dump(
                    {
                        "next": list(snapshot.next),
                        "messages": len(snapshot.values.get("messages", [])),
                    }
                )
            )
            return

        if args.cmd == "history":
            async for snapshot in agent.aget_state_history(config):
                print(
                    _dump(
                        {
                            "next": list(snapshot.next),
                            "messages": len(snapshot.values.get("messages", [])),
                        }
                    )
                )
            return

        if args.cmd == "ask":
            if tracer is not None:
                tracer.message("user", args.text)
            await _run_turn(agent, config, {"messages": [HumanMessage(args.text)]}, tracer)
            return

        # chat: the interactive loop
        while True:
            try:
                text = input("you> ")
            except (EOFError, KeyboardInterrupt):
                break
            if text.strip().lower() in EXIT_WORDS:
                break
            if not text.strip():
                continue
            if tracer is not None:
                tracer.message("user", text)
            await _run_turn(agent, config, {"messages": [HumanMessage(text)]}, tracer)


def main() -> None:
    """The CLI entry point."""
    args = _build_parser().parse_args()
    try:
        asyncio.run(_async_main(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
