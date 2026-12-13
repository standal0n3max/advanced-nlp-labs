"""The Lab 02 harness CLI.

Commands: `ask`, `chat`, `status`, `pause`, `resume`, `cancel`, `limits`, `state`,
`history`, `graph`. Graph and task state live in SQLite, so each CLI invocation is a
new process that continues the same task via `--thread`/`--task-id`.

Guarantees:
- `limits` explicitly raises limits but does NOT reset accumulated spend;
- `pause`/`cancel` stop new steps and save progress/reason;
- `resume` continues from saved progress (without resetting spend);
- unfinished work is not marked `completed`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from typing import Any, cast

from anlp_core.config import Settings, settings_for_lab
from anlp_core.trace import Tracer

from anlp_harness.budgets import BudgetKind
from anlp_harness.checkpoints import open_checkpointer
from anlp_harness.config import HARNESS_LAB, harness_settings
from anlp_harness.harness import Harness, build_harness
from anlp_harness.state import StateStore

EXIT_WORDS = {"/quit", "/exit", "exit", "quit"}

# Commands that do not need a model turn (they work on state/budget).
STATE_COMMANDS = {"status", "pause", "resume", "cancel", "limits", "state", "history", "graph"}


def _build_parser() -> argparse.ArgumentParser:
    """Parse the command-line arguments."""
    parser = argparse.ArgumentParser(prog="anlp-harness", description="Lab 02 — harness")
    parser.add_argument("--thread", default="harness", help="Task ID (history by it)")
    parser.add_argument("--label", default="harness", help="Trace file label")
    parser.add_argument("--task-id", default="default", help="Task ID for budget/state")
    parser.add_argument("--goal", default="", help="Task goal (for state/status)")
    parser.add_argument("--no-mcp", action="store_true", help="Do not attach MCP (debug)")
    parser.add_argument("--no-trace", action="store_true", help="Do not write a JSONL trace")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ask", help="A single request").add_argument("text", help="Request text")
    sub.add_parser("chat", help="Interactive conversation")
    sub.add_parser("status", help="Budget, task status, and queue")
    sub.add_parser("state", help="Saved task state")
    sub.add_parser("history", help="History: queries, queue, ranges, facts")
    sub.add_parser("pause", help="Pause the task")
    sub.add_parser("resume", help="Resume the task from saved progress")
    sub.add_parser("cancel", help="Cancel the task (preserving progress)")
    sub.add_parser("graph", help="Graph diagram (mermaid)")
    limits = sub.add_parser("limits", help="Raise budget limits (spend is preserved)")
    for kind in (
        "llm_input_tokens",
        "llm_output_tokens",
        "steps",
        "tool_calls",
        "web_searches",
        "web_fetches",
        "compactions",
    ):
        limits.add_argument(f"--{kind.replace('_', '-')}", type=int, default=None)
    return parser


def _dump(value: Any) -> str:
    """Serialize a value into readable JSON."""
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


async def _run_turn(harness: Harness, text: str, thread_id: str) -> None:
    """Run one turn and print the final answer."""
    result = await harness.run_turn(text, thread_id=thread_id)
    messages = cast(list[Any], result.get("messages", []))
    for message in reversed(messages):
        content = getattr(message, "content", "")
        if content and getattr(message, "type", "") == "ai":
            print(f"agent> {content}")
            break


def _limits_payload(args: argparse.Namespace) -> dict[BudgetKind, int]:
    """Build the dict of new limits from the CLI arguments (only those passed)."""
    payload: dict[BudgetKind, int] = {}
    mapping: dict[str, BudgetKind] = {
        "llm_input_tokens": "llm_input_tokens",
        "llm_output_tokens": "llm_output_tokens",
        "steps": "steps",
        "tool_calls": "tool_calls",
        "web_searches": "web_searches",
        "web_fetches": "web_fetches",
        "compactions": "compactions",
    }
    for name, kind in mapping.items():
        value = getattr(args, name)
        if isinstance(value, int):
            payload[kind] = value
    return payload


def _handle_state_command(args: argparse.Namespace, harness: Harness) -> bool:
    """Handle a state/budget command. `True` if the command was handled."""
    if args.cmd == "graph":
        print(harness.agent.get_graph().draw_mermaid())
        return True
    if args.cmd == "status":
        print(_dump(harness.status()))
        return True
    if args.cmd == "state":
        if harness.state is None:
            print(_dump({}))
            return True
        task = harness.state.state(args.task_id)
        print(_dump(task.__dict__ if task is not None else {}))
        return True
    if args.cmd == "history":
        print(_dump(harness.history(args.task_id)))
        return True
    if args.cmd == "pause":
        print(_dump({"paused": harness.pause(), "status": harness.status()["task"]}))
        return True
    if args.cmd == "resume":
        print(_dump({"resumed": harness.resume(), "status": harness.status()["task"]}))
        return True
    if args.cmd == "cancel":
        print(_dump({"cancelled": harness.cancel(), "status": harness.status()["task"]}))
        return True
    if args.cmd == "limits":
        payload = _limits_payload(args)
        if not payload:
            print(_dump(harness.status()))
            return True
        snapshot = harness.ledger.raise_limits(payload)
        print(_dump({"updated": payload, "budget": snapshot}))
        return True
    return False


async def _async_main(args: argparse.Namespace) -> None:
    """The main asynchronous CLI logic."""
    cfg: Settings = settings_for_lab(HARNESS_LAB)
    cfg.runtime_dir.mkdir(parents=True, exist_ok=True)

    tracer: Tracer | None = None
    if not args.no_trace:
        tracer = Tracer(cfg.traces_dir, label=args.label)

    state = StateStore(cfg.runtime_dir / "task_state.sqlite")
    state.init_task(args.task_id, goal=args.goal)
    if args.cmd in ("ask", "chat") and args.goal:
        state.update_fields(args.task_id, goal=args.goal)

    async with open_checkpointer(cfg.runtime_dir) as saver:
        harness = await build_harness(
            settings=cfg,
            harness=harness_settings(),
            checkpointer=saver,
            tracer=tracer,
            include_mcp=not args.no_mcp,
            task_id=args.task_id,
            state=state,
        )

        if args.cmd in STATE_COMMANDS and _handle_state_command(args, harness):
            return

        if args.cmd == "ask":
            await _run_turn(harness, args.text, args.thread)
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
            await _run_turn(harness, text, args.thread)


def main() -> None:
    """The CLI entry point."""
    args = _build_parser().parse_args()
    try:
        asyncio.run(_async_main(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
