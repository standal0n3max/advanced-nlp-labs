"""M2 — Worker Temporal: Workflows + Activities + исполнитель Activity.

Worker поднимает один task queue (`TEMPORAL_TASK_QUEUE`) и регистрирует:

- Workflow `IngestWorkflow` (координация, sandbox-safe);
- Activity `ingest_activity` (весь I/O Task 1).

Activity синхронная/асинхронная смешанного типа: Lab 03 ingestion — `async`, но
внутри ходят синхронные ES/FS-вызовы, поэтому задаём `activity_executor`
(`ThreadPoolExecutor`). `max_concurrent_activities` ограничиваем (1–2): общий
чекпоинтер/`StateStore` — SQLite, параллельные Activity ловят lock (грабля Lab 02/03).
`max_workers` executor'а берём не меньше `max_concurrent_activities`, иначе SDK
предупреждает о нехватке потоков для многопоточных Activity.

Запуск: `run_worker` подключается (`client.connect_temporal`) и крутит `worker.run()`
до отмены. Политика retries/timeouts/heartbeat задаётся в `IngestRequest.policy`
(см. `client.py`), а не здесь.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from beartype import beartype
from temporalio.client import Client
from temporalio.worker import Worker

from anlp_temporal.activities import ingest_activity
from anlp_temporal.client import connect_temporal
from anlp_temporal.config import TemporalSettings, temporal_settings
from anlp_temporal.workflows import IngestWorkflow

# Ограничение параллельных Activity: общий SQLite (чекпоинтер/StateStore).
DEFAULT_MAX_CONCURRENT_ACTIVITIES = 2


@beartype
def build_worker(
    client: Client,
    settings: TemporalSettings | None = None,
    *,
    max_concurrent_activities: int = DEFAULT_MAX_CONCURRENT_ACTIVITIES,
) -> Worker:
    """Собрать Worker для task queue лабы (Workflows + Activities + executor).

    `max_workers` executor'а не меньше `max_concurrent_activities`: иначе SDK
    предупреждает, что синхронным Activity не хватит потоков.
    """
    cfg = settings if settings is not None else temporal_settings()
    executor = ThreadPoolExecutor(
        max_workers=max(max_concurrent_activities, DEFAULT_MAX_CONCURRENT_ACTIVITIES),
        thread_name_prefix="anlp-temporal",
    )
    return Worker(
        client,
        task_queue=cfg.task_queue,
        workflows=[IngestWorkflow],
        activities=[ingest_activity],
        activity_executor=executor,
        max_concurrent_activities=max_concurrent_activities,
    )


@beartype
async def run_worker(
    settings: TemporalSettings | None = None,
    *,
    max_concurrent_activities: int = DEFAULT_MAX_CONCURRENT_ACTIVITIES,
) -> None:
    """Подключиться к Temporal и запустить Worker до отмены (Ctrl+C)."""
    cfg = settings if settings is not None else temporal_settings()
    client = await connect_temporal(cfg)
    worker = build_worker(client, cfg, max_concurrent_activities=max_concurrent_activities)
    await worker.run()


__all__ = ["DEFAULT_MAX_CONCURRENT_ACTIVITIES", "build_worker", "run_worker"]
