"""Durable-чекпоинты и хранилище состояния задачи для продолжения после рестарта.

ТЗ Lab 02 («Use durable checkpoints»):
- граф сохраняется `AsyncSqliteSaver` (диск, SQLite), состояние задачи — `StateStore`;
- в новом процессе с теми же `thread_id`/`task_id` восстанавливаются граф, сводка,
  очередь, счётчики, ссылки на артефакты и накопленный расход;
- полная история архивируется отдельно (в чекпоинтах графа), при рестарте
  восстанавливаются summary и состояние контекста.

`AsyncSqliteSaver` — асинхронный контекстный менеджер; здесь — тонкая фабрика,
чтобы CLI и тесты получали одинаково настроенный saver.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from collections.abc import AsyncGenerator
from pathlib import Path

from beartype import beartype
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from anlp_harness.state import StateStore

# Имя файла чекпоинтов графа по умолчанию (в runtime-каталоге лабы).
CHECKPOINT_DB = "checkpoints.sqlite"
STATE_DB = "task_state.sqlite"


@beartype
def checkpoint_path(runtime_dir: Path) -> Path:
    """Путь к SQLite-файлу чекпоинтов графа."""
    runtime_dir.mkdir(parents=True, exist_ok=True)
    return runtime_dir / CHECKPOINT_DB


@beartype
def state_path(runtime_dir: Path) -> Path:
    """Путь к SQLite-файлу состояния задачи."""
    runtime_dir.mkdir(parents=True, exist_ok=True)
    return runtime_dir / STATE_DB


@asynccontextmanager
async def open_checkpointer(runtime_dir: Path) -> AsyncGenerator[AsyncSqliteSaver, None]:
    """Открыть durable-чекпоинтер графа (диск) на время сессии.

    Схема создаётся автоматически (`setup()`), файл переживает рестарт процесса.
    """
    async with AsyncSqliteSaver.from_conn_string(str(checkpoint_path(runtime_dir))) as saver:
        await saver.setup()
        yield saver


__all__ = [
    "CHECKPOINT_DB",
    "STATE_DB",
    "StateStore",
    "checkpoint_path",
    "open_checkpointer",
    "state_path",
]
