"""CLI харнесса Lab 02.

Команды прогона 1: `ask`, `chat`, `status`, `limits`, `graph`.
Команды `pause/resume/cancel/state/history` добавляются на M5 (Прогон 2) вместе
с durable-состоянием задачи.

Важно: `limits` явно поднимает лимиты, но НЕ сбрасывает накопленный расход
(гарантия ТЗ «Total budget»).
"""

from __future__ import annotations

import argparse
import asyncio
import json
from typing import Any, cast

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from anlp_core.config import settings_for_lab
from anlp_core.trace import Tracer

from anlp_harness.budgets import BudgetKind
from anlp_harness.config import HARNESS_LAB, harness_settings
from anlp_harness.harness import Harness, build_harness

EXIT_WORDS = {"/quit", "/exit", "exit", "quit"}


def _build_parser() -> argparse.ArgumentParser:
    """Разобрать аргументы командной строки."""
    parser = argparse.ArgumentParser(prog="anlp-harness", description="Lab 02 — харнесс")
    parser.add_argument("--thread", default="harness", help="ID задачи (история по нему)")
    parser.add_argument("--label", default="harness", help="Метка файла трейса")
    parser.add_argument("--task-id", default="default", help="ID задачи для бюджета")
    parser.add_argument("--no-mcp", action="store_true", help="Не подключать MCP (отладка)")
    parser.add_argument("--no-trace", action="store_true", help="Не писать JSONL-трейс")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ask", help="Один запрос").add_argument("text", help="Текст запроса")
    sub.add_parser("chat", help="Интерактивный диалог")
    sub.add_parser("status", help="Бюджет и состояние харнесса")
    sub.add_parser("graph", help="Диаграмма графа (mermaid)")
    limits = sub.add_parser("limits", help="Поднять лимиты бюджета (расход сохраняется)")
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
    """Сериализовать значение в читаемый JSON."""
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


async def _run_turn(harness: Harness, text: str, thread_id: str) -> None:
    """Выполнить один ход и напечатать финальный ответ."""
    result = await harness.run_turn(text, thread_id=thread_id)
    messages = cast(list[Any], result.get("messages", []))
    for message in reversed(messages):
        content = getattr(message, "content", "")
        if content and getattr(message, "type", "") == "ai":
            print(f"agent> {content}")
            break


def _limits_payload(args: argparse.Namespace) -> dict[BudgetKind, int]:
    """Собрать словарь новых лимитов из аргументов CLI (только заданные)."""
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


async def _async_main(args: argparse.Namespace) -> None:
    """Основная асинхронная логика CLI."""
    cfg = settings_for_lab(HARNESS_LAB)
    cfg.runtime_dir.mkdir(parents=True, exist_ok=True)
    db_path = cfg.runtime_dir / "harness.sqlite"

    tracer: Tracer | None = None
    if not args.no_trace:
        tracer = Tracer(cfg.traces_dir, label=args.label)

    async with AsyncSqliteSaver.from_conn_string(str(db_path)) as saver:
        await saver.setup()
        harness = await build_harness(
            settings=cfg,
            harness=harness_settings(),
            checkpointer=saver,
            tracer=tracer,
            include_mcp=not args.no_mcp,
            task_id=args.task_id,
        )

        if args.cmd == "graph":
            print(harness.agent.get_graph().draw_mermaid())
            return

        if args.cmd == "status":
            print(_dump(harness.status()))
            return

        if args.cmd == "limits":
            payload = _limits_payload(args)
            if not payload:
                print(_dump(harness.status()))
                return
            snapshot = harness.ledger.raise_limits(payload)
            print(_dump({"updated": payload, "budget": snapshot}))
            return

        if args.cmd == "ask":
            await _run_turn(harness, args.text, args.thread)
            return

        # chat: интерактивный цикл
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
    """Точка входа CLI."""
    args = _build_parser().parse_args()
    try:
        asyncio.run(_async_main(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
