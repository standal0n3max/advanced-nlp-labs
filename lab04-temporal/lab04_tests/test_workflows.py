"""M2: Workflow авто-ингеста на реальном Temporal dev-server (`WorkflowEnvironment`).

Runner ингеста подменяется лёгким — Workflow/Activity проверяются без LLM/ES, а сам
Temporal, sandbox, сериализация pydantic и политики ID — настоящие. Дополнительно
проверяем, что `workflows.py` sandbox-safe (в чистом подпроцессе не тянет `anlp_*`).
"""

from __future__ import annotations

import subprocess
import sys

import pytest
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from anlp_temporal.activities import (
    IngestOutcome,
    ingest_activity,
    set_ingest_runner,
)
from anlp_temporal.client import ingest_request, workflow_id_for
from anlp_temporal.config import TemporalSettings
from anlp_temporal.contracts import IngestRequest
from anlp_temporal.worker import build_worker
from anlp_temporal.workflows import IngestWorkflow


def test_workflows_module_is_sandbox_safe() -> None:
    """`workflows` не тянет langchain/ES/anlp_* (иначе sandbox сломает детерминизм).

    Проверка — в чистом подпроцессе: общий процесс pytest уже мог импортировать
    `anlp_*` из других тестов, поэтому `sys.modules` основного процесса не годится.
    """
    code = (
        "import sys, anlp_temporal.workflows as w;"
        "forbidden = ('langchain', 'langchain_core', 'elasticsearch', 'anlp_agent',"
        " 'anlp_nav', 'anlp_harness', 'anlp_temporal.activities');"
        "loaded = [n for n in forbidden if any(m == n or m.startswith(n + '.') for m in sys.modules)];"
        "print(','.join(loaded))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "", result.stdout


async def test_ingest_workflow_runs_activity(
    temporal_env: WorkflowEnvironment,
    temporal_settings_fixture: TemporalSettings,
) -> None:
    """Workflow вызывает Activity, получает `IngestSummary` и durable-ключ не ставит."""
    seen: list[tuple[str, str]] = []

    async def runner(settings: TemporalSettings, folder: str, batch_id: str) -> IngestOutcome:
        seen.append((folder, batch_id))
        return IngestOutcome(documents=2, fragments=5, status="completed")

    set_ingest_runner(runner)
    try:
        async with build_worker(temporal_env.client, temporal_settings_fixture):
            request = ingest_request(
                temporal_settings_fixture, folder="input", batch_id="abc123"
            )
            handle = await temporal_env.client.start_workflow(
                IngestWorkflow.run,
                request,
                id=workflow_id_for("abc123"),
                task_queue=temporal_settings_fixture.task_queue,
            )
            summary = await handle.result()
        assert seen == [("input", "abc123")]
        assert summary.batch_id == "abc123"
        assert summary.documents == 2
        assert summary.fragments == 5
        assert summary.status == "completed"
        # Workflow сам durable-ключ не ставит (это делает Activity после успеха).
        assert not (
            temporal_settings_fixture.base.runtime_dir / "task_state.sqlite"
        ).exists()
    finally:
        set_ingest_runner(None)


async def test_use_existing_reuses_running_run(
    temporal_env: WorkflowEnvironment,
    temporal_settings_fixture: TemporalSettings,
) -> None:
    """Повторный старт при running run переиспользует его (нет второго документа)."""
    calls: list[str] = []

    async def runner(settings: TemporalSettings, folder: str, batch_id: str) -> IngestOutcome:
        calls.append(batch_id)
        return IngestOutcome(documents=1, fragments=1, status="completed")

    set_ingest_runner(runner)
    try:
        async with build_worker(temporal_env.client, temporal_settings_fixture):
            request = ingest_request(
                temporal_settings_fixture, folder="input", batch_id="same"
            )
            first = await temporal_env.client.start_workflow(
                IngestWorkflow.run,
                request,
                id=workflow_id_for("same"),
                task_queue=temporal_settings_fixture.task_queue,
                id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
            second = await temporal_env.client.start_workflow(
                IngestWorkflow.run,
                request,
                id=workflow_id_for("same"),
                task_queue=temporal_settings_fixture.task_queue,
                id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
            assert first.id == second.id
            assert first.run_id == second.run_id
            await first.result()
        assert calls == ["same"]
    finally:
        set_ingest_runner(None)


async def test_reject_duplicate_after_success(
    temporal_env: WorkflowEnvironment,
    temporal_settings_fixture: TemporalSettings,
) -> None:
    """После закрытого успешного run второй старт отклоняется (`REJECT_DUPLICATE`)."""

    async def runner(settings: TemporalSettings, folder: str, batch_id: str) -> IngestOutcome:
        return IngestOutcome(documents=1, fragments=1, status="completed")

    set_ingest_runner(runner)
    try:
        async with build_worker(temporal_env.client, temporal_settings_fixture):
            request = ingest_request(
                temporal_settings_fixture, folder="input", batch_id="done"
            )
            handle = await temporal_env.client.start_workflow(
                IngestWorkflow.run,
                request,
                id=workflow_id_for("done"),
                task_queue=temporal_settings_fixture.task_queue,
                id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
            await handle.result()
            with pytest.raises(WorkflowAlreadyStartedError):
                await temporal_env.client.start_workflow(
                    IngestWorkflow.run,
                    request,
                    id=workflow_id_for("done"),
                    task_queue=temporal_settings_fixture.task_queue,
                    id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
                    id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                )
    finally:
        set_ingest_runner(None)


async def test_activity_retries_then_succeeds(
    temporal_env: WorkflowEnvironment,
    temporal_settings_fixture: TemporalSettings,
) -> None:
    """Конечные ретраи: Activity падает один раз, затем проходит (максимум попыток из запроса)."""
    attempts: list[int] = []

    async def runner(settings: TemporalSettings, folder: str, batch_id: str) -> IngestOutcome:
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("transient")
        return IngestOutcome(documents=1, fragments=1, status="completed")

    set_ingest_runner(runner)
    try:
        settings = temporal_settings_fixture
        async with Worker(
            temporal_env.client,
            task_queue=settings.task_queue,
            workflows=[IngestWorkflow],
            activities=[ingest_activity],
            max_concurrent_activities=1,
        ):
            request = IngestRequest(
                folder="input",
                batch_id="retry",
                policy=ingest_request(settings, folder="input", batch_id="retry").policy,
            )
            handle = await temporal_env.client.start_workflow(
                IngestWorkflow.run,
                request,
                id=workflow_id_for("retry"),
                task_queue=settings.task_queue,
            )
            summary = await handle.result()
        assert len(attempts) == 2
        assert summary.status == "completed"
    finally:
        set_ingest_runner(None)
