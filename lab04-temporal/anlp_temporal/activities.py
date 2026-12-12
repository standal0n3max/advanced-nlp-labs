"""M2 — Activity авто-ингеста (`ingest_activity`): весь I/O Task 1.

Границы Temporal соблюдены: Workflow (`workflows.py`) только координирует, а вся
работа с LLM/ES/файловой системой — здесь. Activity:

1. разрешает папку входа внутри `workspace` (`safe_path`);
2. **организует** готовые файлы из `workspace/input/` в корпус `workspace/data/`
   (детерминированное перемещение; имена сохраняются, конфликт → суффикс `-N`);
3. запускает ingestion Lab 03 (`anlp_nav.ingest.run_ingestion`) с
   `settings=settings_for_lab("lab04-temporal")` и `thread_id=f"ingest:{batch_id}"`;
4. обновляет **статус обработки** в Lab 01-совместимом `catalog.json`
   (`anlp_agent.catalog.Catalog`) — `indexed`/`error` (ТЗ:493);
5. **в конце** ставит durable-ключ `ingest:<batch_id>` в `StateStore` (общий
   `task_id = "lab04-temporal"`, что и читает детектор M1). Ключ после успеха, а не
   до: падение run не теряет файл — детектор снова увидит его (rescan-on-restart).

Activity **идемпотентна**: `document_id`/`fragment_id` стабильны, запись в ES идёт по
стабильным `_id`, поэтому повторный запуск перезаписывает те же записи, а не плодит
дубли. Периодический `activity.heartbeat()` держит `heartbeat_timeout` живым, чтобы
рестарт Worker'а демонстрировался быстро (без ожидания `start_to_close_timeout`).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from beartype import beartype
from temporalio import activity

from anlp_agent.catalog import Catalog
from anlp_core.paths import relative_to_root, safe_path
from anlp_core.schemas import IndexingStatus
from anlp_core.trace import Tracer
from anlp_harness.state import StateStore
from anlp_nav.ingest import run_ingestion
from anlp_nav.levels import iter_corpus_files
from anlp_temporal.config import TemporalSettings, temporal_settings
from anlp_temporal.contracts import (
    INGEST_ACTIVITY_NAME,
    IngestRequest,
    IngestStatus,
    IngestSummary,
    ingest_batch_key,
)
from anlp_temporal.detect import STATE_TASK_ID, iter_input_files


@dataclass(frozen=True)
class IngestOutcome:
    """Итог ингеста батча (внутренний, до упаковки в `IngestSummary`)."""

    documents: int
    fragments: int
    status: IngestStatus


# Тип runner'а ингеста: позволяет подменить тяжёлую часть в детерминированных тестах
# (Workflow/Activity проверяются без LLM/ES).
IngestRunner = Callable[[TemporalSettings, str, str], Awaitable[IngestOutcome]]


@beartype
def resolve_folder(settings: TemporalSettings, folder: str) -> Path:
    """Разрешить папку входа внутри `workspace` (защита от побега пути)."""
    return safe_path(settings.workspace_root, folder, must_exist=True)


@beartype
def unique_target(data_dir: Path, name: str) -> Path:
    """Свободный путь в корпусе: имя сохраняется, конфликт → суффикс `-N`."""
    target = data_dir / name
    if not target.exists():
        return target
    stem = Path(name).stem
    suffix = Path(name).suffix
    index = 1
    while True:
        candidate = data_dir / f"{stem}-{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


@beartype
def organize_files(input_dir: Path, data_dir: Path) -> list[str]:
    """Переместить готовые файлы из `input` в корпус `data`; вернуть их пути.

    Перемещение идемпотентно: после успешного ингеста `input` пуст, повторный вызов
    ничего не делает. Уже организованный корпус Lab 03 `ingest_folder` переиндексирует
    идемпотентно (стабильные `document_id`).
    """
    data_dir.mkdir(parents=True, exist_ok=True)
    moved: list[str] = []
    for path in iter_input_files(input_dir):
        target = unique_target(data_dir, path.name)
        path.replace(target)
        moved.append(relative_to_root(data_dir, target))
    return moved


@beartype
def register_corpus(settings: TemporalSettings, *, status: IndexingStatus) -> int:
    """Зарегистрировать файлы корпуса в каталоге Lab 01 со статусом обработки.

    Идемпотентно: `Catalog.register` ищет запись по текущему пути и сохраняет
    `document_id`, поэтому повторный вызов не создаёт дублей и не меняет ID.
    """
    data_dir = settings.data_dir
    catalog = Catalog(root_override=settings.workspace_root)
    count = 0
    for path in iter_corpus_files(data_dir):
        relative = relative_to_root(data_dir, path)
        parts = Path(relative).parts
        category = parts[0] if len(parts) > 1 else "root"
        catalog.register(path, title=Path(relative).stem, category=category, status=status)
        count += 1
    return count


@beartype
def open_state_store(settings: TemporalSettings) -> StateStore:
    """Открыть общий `StateStore` лабы (durable-ключи ингеста)."""
    settings.base.runtime_dir.mkdir(parents=True, exist_ok=True)
    return StateStore(settings.base.runtime_dir / "task_state.sqlite")


@beartype
def open_tracer(settings: TemporalSettings, batch_id: str) -> Tracer:
    """Трейсер ингеста батча (`traces/ingest-<batch_id>-<run_id>.jsonl`)."""
    traces_dir = settings.base.traces_dir
    traces_dir.mkdir(parents=True, exist_ok=True)
    return Tracer(traces_dir, label=f"ingest-{batch_id}")


@beartype
async def run_ingest(
    settings: TemporalSettings, folder: str, batch_id: str
) -> IngestOutcome:
    """Ингест батча: организовать → Lab 03 ingestion → статус → durable-ключ.

    Порядок важен: ключ ставится **последним** (после записи L0/L1/L2 и статуса).
    При ошибке каталог получает статус `error`, ключ не ставится — файлы не потеряны.

    `run_ingestion` ждёт путь **относительно** корня workspace (внутри он зовёт
    `safe_path(root, str(folder))`), поэтому абсолютный путь туда не передаём.
    """
    input_dir = resolve_folder(settings, folder)
    relative_folder = relative_to_root(settings.workspace_root, input_dir)
    data_dir = settings.data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    store = open_state_store(settings)
    tracer = open_tracer(settings, batch_id)
    try:
        organize_files(input_dir, data_dir)
        try:
            result = await run_ingestion(
                Path(relative_folder),
                settings.base,
                tracer=tracer,
                thread_id=f"ingest:{batch_id}",
            )
        except Exception:
            register_corpus(settings, status="error")
            raise
        status: IngestStatus = "completed" if result.documents > 0 else "partial"
        register_corpus(settings, status="indexed")
        store.mark_operation(STATE_TASK_ID, ingest_batch_key(batch_id))
        return IngestOutcome(
            documents=result.documents, fragments=result.fragments, status=status
        )
    finally:
        store.close()


async def _default_ingest_runner(
    settings: TemporalSettings, folder: str, batch_id: str
) -> IngestOutcome:
    """Runner по умолчанию: настоящий ingestion Lab 03 (LLM/ES/FS)."""
    return await run_ingest(settings, folder, batch_id)


# Текущий runner ингеста (подменяется в тестах через `set_ingest_runner`).
_ingest_runner: IngestRunner = _default_ingest_runner


@beartype
def set_ingest_runner(runner: IngestRunner | None) -> None:
    """Подменить runner ингеста (тесты: без LLM/ES) или вернуть дефолтный."""
    global _ingest_runner
    _ingest_runner = runner if runner is not None else _default_ingest_runner


@asynccontextmanager
async def _heartbeat_loop(interval: float, *details: object) -> AsyncGenerator[None, None]:
    """Периодически слать `activity.heartbeat()` во время длинной работы.

    Первый heartbeat отправляется сразу (Activity стартовала), затем — каждые
    `interval` секунд. Без этого убийство Worker'а ждало бы весь
    `start_to_close_timeout`, и рестарт демонстрировался бы невоспроизводимо долго
    (грабля из плана).
    """
    activity.heartbeat(*details)

    async def beat() -> None:
        while True:
            await asyncio.sleep(interval)
            activity.heartbeat(*details)

    task = asyncio.create_task(beat())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


@activity.defn(name=INGEST_ACTIVITY_NAME)
@beartype
async def ingest_activity(request: IngestRequest) -> IngestSummary:
    """Activity ингеста: выполнить runner и вернуть сводку для Workflow.

    Настройки читаются здесь (Activity — не sandbox), поэтому Workflow остаётся
    детерминированным и импортирует только `contracts`/`temporalio`.
    """
    settings = temporal_settings()
    interval = max(request.policy.heartbeat_seconds / 3.0, 1.0)
    async with _heartbeat_loop(interval, "ingest", request.batch_id):
        outcome = await _ingest_runner(settings, request.folder, request.batch_id)
    return IngestSummary(
        documents=outcome.documents,
        fragments=outcome.fragments,
        batch_id=request.batch_id,
        status=outcome.status,
    )


__all__ = [
    "IngestOutcome",
    "IngestRunner",
    "ingest_activity",
    "open_state_store",
    "open_tracer",
    "organize_files",
    "register_corpus",
    "resolve_folder",
    "run_ingest",
    "set_ingest_runner",
    "unique_target",
]
