"""CLI харнесса Lab 02.

Команды: `ask`, `chat`, `status`, `pause`, `resume`, `cancel`, `limits`, `state`,
`history`, `graph`. Состояние графа и задачи — в SQLite, поэтому каждый вызов CLI
это новый процесс, который продолжает ту же задачу по `--thread`/`--task-id`.

Гарантии ТЗ:
- `limits` явно поднимает лимиты, но НЕ сбрасывает накопленный расход;
- `pause`/`cancel` останавливают новые шаги и сохраняют прогресс/причину;
- `resume` продолжает с сохранённого прогресса (без сброса расхода);
- незавершённое не помечается `completed`.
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

# Команды, не требующие запуска хода модели (работают с состоянием/бюджетом).
STATE_COMMANDS = {"status", "pause", "resume", "cancel", "limits", "state", "history", "graph"}


def _build_parser() -> argparse.ArgumentParser:
    """Разобрать аргументы командной строки."""
    parser = argparse.ArgumentParser(prog="anlp-harness", description="Lab 02 — харнесс")
    parser.add_argument("--thread", default="harness", help="ID задачи (история по нему)")
    parser.add_argument("--label", default="harness", help="Метка файла трейса")
    parser.add_argument("--task-id", default="default", help="ID задачи для бюджета/состояния")
    parser.add_argument("--goal", default="", help="Цель задачи (для state/status)")
    parser.add_argument("--no-mcp", action="store_true", help="Не подключать MCP (отладка)")
    parser.add_argument("--no-trace", action="store_true", help="Не писать JSONL-трейс")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ask", help="Один запрос").add_argument("text", help="Текст запроса")
    sub.add_parser("chat", help="Интерактивный диалог")
    sub.add_parser("status", help="Бюджет, статус задачи и очередь")
    sub.add_parser("state", help="Сохранённое состояние задачи")
    sub.add_parser("history", help="История: запросы, очередь, диапазоны, факты")
    sub.add_parser("pause", help="Поставить задачу на паузу")
    sub.add_parser("resume", help="Продолжить задачу с сохранённого прогресса")
    sub.add_parser("cancel", help="Отменить задачу (сохранив прогресс)")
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


def _handle_state_command(args: argparse.Namespace, harness: Harness) -> bool:
    """Обработать команду состояния/бюджета. `True`, если команда обработана."""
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
    """Основная асинхронная логика CLI."""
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
