"""CLI Lab 03: навигационный поиск, ingestion, coverage и управление задачей.

Команды:

- `bootstrap-es` — создать индексы L0/L1/L2 (M0/M1);
- `ingest --folder <папка>` — построить L0/L1/L2 и записать в ES (M2);
- `nav <document_id>` — структура L1 и секции L2 (M3);
- `search <level> <mode> <query>` — одна из 6 комбинаций поиска (M3);
- `ask "текст"` / `chat` — главный агент с делегированием deep/exhaustive (M4);
- `coverage` — покрытие exhaustive-обхода (covered/uncovered) из durable-реестра (M5);
- `state` / `history` / `graph` — состояние, история и граф из харнесса (Lab 02);
- `pause` / `resume` / `cancel` / `limits` — управление задачей из харнесса (Lab 02).

Каждый вызов CLI — новый процесс; состояние графа/задачи/бюджета/покрытия лежит в
SQLite (`runtime/lab03-navigation/`) и переживает рестарт. `settings` передаётся явно
(изоляция путей Lab 03).
"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from beartype import beartype

from anlp_core.trace import Tracer
from anlp_harness.budgets import BudgetKind
from anlp_harness.checkpoints import open_checkpointer
from anlp_harness.harness import Harness
from anlp_nav.agents import COVERAGE_DB, NavStack, build_main_agent
from anlp_nav.bootstrap_es import bootstrap_indexes
from anlp_nav.config import NavSettings, nav_settings
from anlp_nav.es_backend import elastic_backend
from anlp_nav.ingest import ingest_folder
from anlp_nav.registry import CoverageRegistry

EXIT_WORDS = {"/quit", "/exit", "exit", "quit"}

# Команды, работающие с состоянием/бюджетом без хода модели.
STATE_COMMANDS = {
    "status", "pause", "resume", "cancel", "limits", "state", "history", "graph",
}

# Команды, требующие главного агента (ES-бэкенд + харнесс).
AGENT_COMMANDS = {"ask", "chat"}


def _dump(value: Any) -> str:
    """Сериализовать значение в читаемый JSON."""
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


# --- синхронные команды (без LLM) ---


@beartype
def _cmd_bootstrap() -> int:
    """Создать индексы L0/L1/L2 (идемпотентно)."""
    indexes = bootstrap_indexes()
    print(f"Индексы созданы: {indexes}")
    return 0


@beartype
def _cmd_ingest(folder: str, *, with_embeddings: bool = True) -> int:
    """Детерминированно построить уровни корпуса и записать в ES.

    Относительный `folder` считается от корня лабы (как в README:
    `anlp-nav ingest --folder workspace/data`). Agentic-режим (LLM организует
    папку) — `--agentic` и `_async_main`.
    """
    cfg = nav_settings()
    target = Path(folder)
    if not target.is_absolute():
        target = cfg.base.lab_root / folder
    result = ingest_folder(target, cfg, with_embeddings=with_embeddings)
    print(f"Ingestion: {result.documents} документов, {result.fragments} фрагментов L2")
    return 0


@beartype
def _cmd_nav(document_id: str) -> int:
    """Показать структуру L1 и секции L2 документа."""
    backend = elastic_backend()
    summary = backend.get_l1(document_id)
    if summary is None:
        print(f"L1 не найден: {document_id}")
        return 1
    print(f"{summary.title} ({summary.document_id})")
    print(summary.summary)
    for section in summary.structure:
        print(f"  [{section.start_line}-{section.end_line}] {section.title} ({section.section_id})")
    return 0


@beartype
def _cmd_search(level: str, mode: str, query: str) -> int:
    """Выполнить одну из 6 комбинаций поиска и напечатать выдачу."""
    backend = elastic_backend()
    if mode == "full-text":
        page = backend.full_text(level, query, scope=None, page=1, page_size=5, complete=False, cursor=None)  # type: ignore[arg-type]
    elif mode == "grep":
        page = backend.grep(level, query, scope=None, page=1, page_size=5, complete=False, cursor=None)  # type: ignore[arg-type]
    elif mode == "vector":
        page = backend.vector(level, query, scope=None, page=1, page_size=5, complete=False, cursor=None)  # type: ignore[arg-type]
    else:
        print("mode должен быть full-text | grep | vector")
        return 1
    print(f"{mode} {level}: total={page.total}")
    for hit in page.hits:
        print(f"  {hit.hit_id} ({hit.path}:{hit.start_line}-{hit.end_line}) {hit.snippet[:80]}")
    return 0


@beartype
def coverage_report(path: Path, task_id: str) -> int:
    """Напечатать покрытие обхода из реестра по указанному пути. Вернуть код выхода."""
    if not path.exists():
        print(f"Реестр покрытия не найден: {path}")
        return 1
    registry = CoverageRegistry(path)
    scan_task = task_id if task_id.endswith(":exhaustive") else f"{task_id}:exhaustive"
    status = registry.status(scan_task)
    if status is None:
        print(f"Задача обхода не найдена: {scan_task}")
        registry.close()
        return 1
    coverage = registry.coverage(scan_task)
    print(f"Статус: {status}")
    print(_dump(coverage.to_dict()))
    registry.close()
    return 0


@beartype
def _cmd_coverage(task_id: str, settings: NavSettings | None = None) -> int:
    """Показать покрытие exhaustive-обхода (covered/uncovered) из durable-реестра."""
    cfg = settings if settings is not None else nav_settings()
    return coverage_report(cfg.base.runtime_dir / COVERAGE_DB, task_id)


# --- сборка агента и запуск хода ---


@beartype
def _nav_stack(
    cfg: NavSettings, *, tracer: Tracer | None, task_id: str, checkpointer: Any
) -> NavStack:
    """Собрать `NavStack` для CLI: ES-бэкенд, трейс, общий бюджет/состояние."""
    return NavStack(
        nav=cfg,
        backend=elastic_backend(cfg),
        checkpointer=checkpointer,
        tracer=tracer,
        task_id=task_id,
    )


@beartype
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
    names: tuple[BudgetKind, ...] = (
        "llm_input_tokens", "llm_output_tokens", "steps", "tool_calls",
        "web_searches", "web_fetches", "compactions",
    )
    for name in names:
        value = getattr(args, name)
        if isinstance(value, int):
            payload[name] = value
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


@beartype
async def _agentic_ingest(folder: str, *, tracer_label: str) -> int:
    """Agentic ingestion: LLM организует папку, затем детерминированно пишутся уровни."""
    from anlp_nav.ingest import run_ingestion

    cfg = nav_settings()
    cfg.base.runtime_dir.mkdir(parents=True, exist_ok=True)
    target = Path(folder)
    if not target.is_absolute():
        target = cfg.base.lab_root / folder
    # `run_ingestion` принимает путь относительно корня workspace (гарантия safe_path).
    relative = target.resolve().relative_to(cfg.base.workspace_root.resolve()).as_posix()
    tracer = Tracer(cfg.base.traces_dir, label=tracer_label)
    result = await run_ingestion(Path(relative), cfg.base, tracer=tracer, thread_id="ingest")
    print(f"Agentic ingestion: {result.documents} документов, {result.fragments} фрагментов L2")
    return 0


@beartype
async def _async_main(args: argparse.Namespace) -> int:
    """Основная асинхронная логика CLI (агент, состояние, покрытие)."""
    cfg = nav_settings()
    cfg.base.runtime_dir.mkdir(parents=True, exist_ok=True)

    if args.cmd == "coverage":
        return _cmd_coverage(str(args.task_id))

    if args.cmd == "ingest" and args.agentic:
        return await _agentic_ingest(str(args.folder), tracer_label=str(args.label))

    tracer: Tracer | None = None
    if not args.no_trace:
        tracer = Tracer(cfg.base.traces_dir, label=str(args.label))

    async with open_checkpointer(cfg.base.runtime_dir) as saver:
        stack = _nav_stack(cfg, tracer=tracer, task_id=str(args.task_id), checkpointer=saver)
        harness = await build_main_agent(stack)

        if args.cmd in STATE_COMMANDS and _handle_state_command(args, harness):
            return 0

        if args.cmd == "ask":
            await _run_turn(harness, str(args.text), str(args.thread))
            return 0

        if args.cmd == "chat":
            while True:
                try:
                    text = input("you> ")
                except (EOFError, KeyboardInterrupt):
                    break
                if text.strip().lower() in EXIT_WORDS:
                    break
                if not text.strip():
                    continue
                await _run_turn(harness, text, str(args.thread))
            return 0
    return 0


@beartype
def build_parser() -> argparse.ArgumentParser:
    """Собрать парсер аргументов CLI."""
    parser = argparse.ArgumentParser(prog="anlp-nav", description="Lab 03 — navigational search")
    parser.add_argument("--thread", default="nav", help="ID разговора (история по нему)")
    parser.add_argument("--task-id", default="nav", help="ID задачи (бюджет/состояние/покрытие)")
    parser.add_argument("--label", default="nav", help="Метка файла трейса")
    parser.add_argument("--no-trace", action="store_true", help="Не писать JSONL-трейс")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("bootstrap-es", help="Создать индексы L0/L1/L2 (идемпотентно)")

    ingest = sub.add_parser("ingest", help="Построить L0/L1/L2 и записать в ES")
    ingest.add_argument("--folder", required=True, help="Папка корпуса (например workspace/data)")
    ingest.add_argument(
        "--no-embeddings", action="store_true",
        help="Не считать эмбеддинги (детерминированный прогон без сети)",
    )
    ingest.add_argument(
        "--agentic", action="store_true",
        help="Agentic-режим: LLM организует папку, затем пишутся уровни (нужен ключ)",
    )

    nav = sub.add_parser("nav", help="Структура L1 и секции L2 документа")
    nav.add_argument("document_id", help="document_id из L0")

    search = sub.add_parser("search", help="Одна из 6 комбинаций поиска")
    search.add_argument("level", choices=["l1", "l2"])
    search.add_argument("mode", choices=["full-text", "grep", "vector"])
    search.add_argument("query")

    sub.add_parser("ask", help="Один запрос главному агенту").add_argument("text")
    sub.add_parser("chat", help="Интерактивный диалог (deep/exhaustive делегирование)")
    sub.add_parser("coverage", help="Покрытие exhaustive-обхода (covered/uncovered)")
    sub.add_parser("status", help="Бюджет и статус задачи")
    sub.add_parser("state", help="Сохранённое состояние задачи")
    sub.add_parser("history", help="История: запросы, очередь, диапазоны, факты")
    sub.add_parser("pause", help="Поставить задачу на паузу")
    sub.add_parser("resume", help="Продолжить задачу с сохранённого прогресса")
    sub.add_parser("cancel", help="Отменить задачу (сохранив прогресс)")
    sub.add_parser("graph", help="Диаграмма графа (mermaid)")

    limits = sub.add_parser("limits", help="Поднять лимиты бюджета (расход сохраняется)")
    for kind in (
        "llm_input_tokens", "llm_output_tokens", "steps", "tool_calls",
        "web_searches", "web_fetches", "compactions",
    ):
        limits.add_argument(f"--{kind.replace('_', '-')}", type=int, default=None)
    return parser


@beartype
def main(argv: Sequence[str] | None = None) -> int:
    """Точка входа CLI. Вернуть код выхода."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd == "bootstrap-es":
        return _cmd_bootstrap()
    if args.cmd == "ingest" and not args.agentic:
        return _cmd_ingest(str(args.folder), with_embeddings=not bool(args.no_embeddings))
    if args.cmd == "nav":
        return _cmd_nav(str(args.document_id))
    if args.cmd == "search":
        return _cmd_search(str(args.level), str(args.mode), str(args.query))
    if args.cmd is None:
        parser.print_help()
        return 0
    try:
        return asyncio.run(_async_main(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
