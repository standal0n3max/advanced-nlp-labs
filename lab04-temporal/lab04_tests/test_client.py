"""M2: клиент Temporal — подключение по адресу, форма запроса и дедуп запуска.

`connect_temporal` проверяется против реального локального dev-server: адрес берётся
из настроек (`TEMPORAL_ADDRESS`), клиент создаётся с `pydantic_data_converter`.
Дедуп: `start_ingest` дважды при running run переиспользует один run; после закрытого
**упавшего** run повторный старт отклоняется, и файлы подхватывает rescan детектора.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.testing import WorkflowEnvironment

from anlp_temporal.activities import IngestOutcome, set_ingest_runner
from anlp_temporal.client import (
    connect_temporal,
    ingest_request,
    start_ingest,
    workflow_id_for,
)
from anlp_temporal.config import TemporalSettings
from anlp_temporal.detect import Detector
from anlp_temporal.worker import build_worker

from .conftest import write_input


def test_workflow_id_is_deterministic() -> None:
    """Workflow ID детерминирован по `batch_id` (основа первичного дедупа)."""
    assert workflow_id_for("abc") == "ingest-abc"
    assert workflow_id_for("abc") == workflow_id_for("abc")


def test_ingest_request_carries_policy(temporal_settings_fixture: TemporalSettings) -> None:
    """`ingest_request` переносит лимиты Activity из настроек лабы в запрос."""
    request = ingest_request(temporal_settings_fixture, folder="input", batch_id="b")
    assert request.folder == "input"
    assert request.batch_id == "b"
    assert request.policy.maximum_attempts == temporal_settings_fixture.activity_max_attempts
    assert request.policy.heartbeat_seconds == temporal_settings_fixture.heartbeat_seconds


async def test_connect_uses_address_and_dedups(
    temporal_env: WorkflowEnvironment,
    make_temporal_settings: Callable[..., TemporalSettings],
) -> None:
    """`connect_temporal` подключается по адресу из настроек; дедуп переиспользует run."""
    target = temporal_env.client.service_client.config.target_host
    settings = make_temporal_settings(
        TEMPORAL_ADDRESS=target, TEMPORAL_TASK_QUEUE="q-client"
    )
    client = await connect_temporal(settings)
    calls: list[str] = []

    async def runner(cfg: TemporalSettings, folder: str, batch_id: str) -> IngestOutcome:
        calls.append(batch_id)
        return IngestOutcome(documents=1, fragments=2, status="completed")

    set_ingest_runner(runner)
    try:
        async with build_worker(client, settings, max_concurrent_activities=1):
            first = await start_ingest(client, settings, folder="input", batch_id="dup")
            second = await start_ingest(client, settings, folder="input", batch_id="dup")
            assert first.id == second.id
            assert first.run_id == second.run_id
            summary = await first.result()
        assert calls == ["dup"]
        assert summary.batch_id == "dup"
        assert summary.documents == 1
    finally:
        set_ingest_runner(None)


async def test_failed_run_requires_rescan(
    temporal_env: WorkflowEnvironment,
    make_temporal_settings: Callable[..., TemporalSettings],
    lab_root: Path,
) -> None:
    """После закрытого упавшего run старт отклоняется; файлы подхватывает rescan детектора.

    `USE_EXISTING` покрывает только *running* run, а `REJECT_DUPLICATE` — закрытый
    успешный; закрытый **упавший** run требует rescan (durable-ключ не поставлен —
    ТЗ:523 «No lost files»).
    """
    target = temporal_env.client.service_client.config.target_host
    settings = make_temporal_settings(
        TEMPORAL_ADDRESS=target, TEMPORAL_TASK_QUEUE="q-rescan"
    )
    client = await connect_temporal(settings)

    async def failing_runner(cfg: TemporalSettings, folder: str, batch_id: str) -> IngestOutcome:
        raise RuntimeError("boom")

    write_input(lab_root, "note.md", "# Note\n\nbody")
    set_ingest_runner(failing_runner)
    try:
        async with build_worker(client, settings, max_concurrent_activities=1):
            handle = await start_ingest(client, settings, folder="input", batch_id="bad")
            with pytest.raises(Exception, match="Workflow execution failed"):
                await handle.result()
            with pytest.raises(WorkflowAlreadyStartedError):
                await start_ingest(client, settings, folder="input", batch_id="bad")
    finally:
        set_ingest_runner(None)

    # Durable-ключ не поставлен → детектор снова видит батч как необработанный.
    detector = Detector(settings)
    pending = detector.pending()
    assert pending is not None
    assert pending.folder == "input"
    assert pending.files == ("note.md",)
