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

from anlp_temporal.activities import (
    AnalysisOutcome,
    IngestOutcome,
    set_analyze_runner,
    set_freeze_runner,
    set_ingest_runner,
    set_report_index_client,
)
from anlp_temporal.client import (
    connect_temporal,
    ingest_request,
    report_request,
    report_workflow_id_for,
    start_ingest,
    start_report,
    workflow_id_for,
)
from anlp_temporal.config import TemporalSettings
from anlp_temporal.contracts import ReportScope
from anlp_temporal.detect import Detector
from anlp_temporal.reports import corpus_hash_for
from anlp_temporal.worker import build_worker

from .conftest import write_input
from .test_reports import FakeReportES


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


# --- M3: клиент отчётов ---


def test_report_workflow_id_and_period() -> None:
    """Workflow ID отчёта детерминирован по периоду; `current_period` — `YYYY-MM-DDTHH:MM`."""
    from datetime import UTC, datetime

    from anlp_temporal.client import current_period

    assert report_workflow_id_for("2026-12-13T02:00") == "report-2026-12-13T02:00"
    moment = datetime(2026, 12, 13, 5, 7, tzinfo=UTC)
    assert current_period(moment) == "2026-12-13T05:07"


def test_report_request_carries_policy(temporal_settings_fixture: TemporalSettings) -> None:
    """`report_request` переносит период и лимиты Activity из настроек лабы."""
    request = report_request(temporal_settings_fixture, period="2026-12-13T02:00")
    assert request.period == "2026-12-13T02:00"
    assert request.policy.maximum_attempts == temporal_settings_fixture.activity_max_attempts
    assert request.policy.heartbeat_seconds == temporal_settings_fixture.heartbeat_seconds


async def test_start_report_dedups_by_workflow_id(
    temporal_env: WorkflowEnvironment,
    make_temporal_settings: Callable[..., TemporalSettings],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`start_report` переиспользует running run (дедуп по Temporal ID)."""
    import anlp_temporal.activities as activities

    target = temporal_env.client.service_client.config.target_host
    settings = make_temporal_settings(
        TEMPORAL_ADDRESS=target, TEMPORAL_TASK_QUEUE="q-report"
    )
    client = await connect_temporal(settings)
    monkeypatch.setattr(activities, "temporal_settings", lambda: settings)
    fake = FakeReportES()
    calls: list[str] = []

    async def freeze_runner(cfg: TemporalSettings) -> ReportScope:
        del cfg
        return ReportScope(document_ids=(), corpus_hash=corpus_hash_for([]))

    async def analyze_runner(
        cfg: TemporalSettings, period: str, scope: ReportScope
    ) -> AnalysisOutcome:
        del cfg, scope
        calls.append(period)
        return AnalysisOutcome(
            report_markdown="тело",
            title="Темы",
            documents_covered=0,
            documents_total=0,
            status="completed",
        )

    set_freeze_runner(freeze_runner)
    set_analyze_runner(analyze_runner)
    set_report_index_client(fake)
    try:
        async with build_worker(client, settings, max_concurrent_activities=1):
            first = await start_report(client, settings, period="2026-12-13T02:00")
            second = await start_report(client, settings, period="2026-12-13T02:00")
            assert first.id == second.id
            assert first.run_id == second.run_id
            ref = await first.result()
        assert calls == ["2026-12-13T02:00"]
        assert ref.report_id
    finally:
        set_freeze_runner(None)
        set_analyze_runner(None)
        set_report_index_client(None)
