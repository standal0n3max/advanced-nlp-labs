"""Durable checkpoints and task state for resuming after a restart.

- The graph is saved by `AsyncSqliteSaver` (disk, SQLite); task state is saved by
  `StateStore`.
- In a new process with the same `thread_id`/`task_id`, the graph, summary, queue,
  counters, artifact references, and accumulated spend are restored.
- The full history is archived separately (in the graph checkpoints); on a restart
  the summary and the context state are restored.

`AsyncSqliteSaver` is an asynchronous context manager; this module is a thin factory
so the CLI and tests get an identically configured saver.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from collections.abc import AsyncGenerator
from pathlib import Path

from beartype import beartype
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from anlp_harness.state import StateStore

# Default file name of the graph checkpoints (in the lab's runtime dir).
CHECKPOINT_DB = "checkpoints.sqlite"
STATE_DB = "task_state.sqlite"


@beartype
def checkpoint_path(runtime_dir: Path) -> Path:
    """Path to the SQLite file of graph checkpoints."""
    runtime_dir.mkdir(parents=True, exist_ok=True)
    return runtime_dir / CHECKPOINT_DB


@beartype
def state_path(runtime_dir: Path) -> Path:
    """Path to the SQLite file of task state."""
    runtime_dir.mkdir(parents=True, exist_ok=True)
    return runtime_dir / STATE_DB


@asynccontextmanager
async def open_checkpointer(runtime_dir: Path) -> AsyncGenerator[AsyncSqliteSaver, None]:
    """Open the durable graph checkpointer (disk) for the session.

    The schema is created automatically (`setup()`); the file survives a process
    restart.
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
