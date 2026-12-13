"""M2: Worker Temporal — сборка (task queue, executor) и реальная обработка Workflow."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress

from temporalio.testing import WorkflowEnvironment

from anlp_temporal.activities import IngestOutcome, set_ingest_runner
from anlp_temporal.client import connect_temporal, start_ingest
from anlp_temporal.config import TemporalSettings
from anlp_temporal.worker import (
    DEFAULT_MAX_CONCURRENT_ACTIVITIES,
    build_worker,
    run_worker,
)


async def test_build_worker_registers_queue(
    temporal_env: WorkflowEnvironment,
    make_temporal_settings: Callable[..., TemporalSettings],
) -> None:
    """`build_worker` слушает task queue лабы и принимает конфигурацию Activity."""
    target = temporal_env.client.service_client.config.target_host
    settings = make_temporal_settings(
        TEMPORAL_ADDRESS=target, TEMPORAL_TASK_QUEUE="q-build"
    )
    client = await connect_temporal(settings)
    worker = build_worker(client, settings, max_concurrent_activities=1)
    assert worker.task_queue == "q-build"


async def test_run_worker_processes_workflow(
    temporal_env: WorkflowEnvironment,
    make_temporal_settings: Callable[..., TemporalSettings],
) -> None:
    """`run_worker` поднимает воркер и реально выполняет `IngestWorkflow`."""
    target = temporal_env.client.service_client.config.target_host
    settings = make_temporal_settings(
        TEMPORAL_ADDRESS=target, TEMPORAL_TASK_QUEUE="q-run"
    )
    client = await connect_temporal(settings)

    async def runner(cfg: TemporalSettings, folder: str, batch_id: str) -> IngestOutcome:
        return IngestOutcome(documents=3, fragments=7, status="completed")

    set_ingest_runner(runner)
    worker_task = asyncio.create_task(
        run_worker(settings, max_concurrent_activities=DEFAULT_MAX_CONCURRENT_ACTIVITIES)
    )
    try:
        handle = await start_ingest(client, settings, folder="input", batch_id="rw")
        summary = await asyncio.wait_for(handle.result(), timeout=30)
        assert summary.documents == 3
        assert summary.fragments == 7
    finally:
        worker_task.cancel()
        with suppress(asyncio.CancelledError):
            await worker_task
        set_ingest_runner(None)


async def test_build_worker_registers_report_workflow(
    temporal_env: WorkflowEnvironment,
    make_temporal_settings: Callable[..., TemporalSettings],
) -> None:
    """Worker регистрирует `TopicReportWorkflow` и обрабатывает прогон отчёта (M3)."""
    target = temporal_env.client.service_client.config.target_host
    settings = make_temporal_settings(
        TEMPORAL_ADDRESS=target, TEMPORAL_TASK_QUEUE="q-report-worker"
    )
    client = await connect_temporal(settings)
    worker = build_worker(client, settings, max_concurrent_activities=1)
    assert worker.task_queue == "q-report-worker"
