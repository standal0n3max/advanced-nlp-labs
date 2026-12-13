"""Клиент Temporal: подключение, запуск `IngestWorkflow` (Task 1) и `TopicReportWorkflow` (Task 2).

Двухуровневая идемпотентность Task 1:

1. **Temporal ID** (этот модуль): Workflow ID = `ingest-<batch_id>`, политика
   `id_conflict_policy=USE_EXISTING` (повторный сигнал при *running* переиспользует
   тот же run) + `id_reuse_policy=REJECT_DUPLICATE` (после *закрытого успешного* run
   новый старт отклоняется — второго документа не будет). `USE_EXISTING` **не**
   покрывает закрытый *упавший* run — его переигрывает rescan детектора по durable-ключу.
2. **Durable-ключ в Activity** (`activities.py`): `ingest:<batch_id>` ставится после
   успешной записи L0/L1/L2 и статуса.

Task 2 (`start_report`) запускает `TopicReportWorkflow` по периоду; дедуп отчёта —
durable-ключ `report:<period>` в Activity `publish_report_activity` (плюс `report_id`
= sha1(period) как `_id` записи в ES), поэтому повторный прогон не создаёт второй отчёт.

Клиент создаётся с `pydantic_data_converter`, чтобы контракты ходили как pydantic-модели
(границы payload — только ID и небольшие счётчики).
"""

from __future__ import annotations

from datetime import UTC, datetime

from beartype import beartype
from temporalio.client import Client, WorkflowHandle
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.contrib.pydantic import pydantic_data_converter

from anlp_temporal.config import TemporalSettings, temporal_settings
from anlp_temporal.contracts import (
    ActivityPolicy,
    IngestRequest,
    IngestSummary,
    ReportRef,
    ReportRequest,
)
from anlp_temporal.workflows import IngestWorkflow, TopicReportWorkflow

# Таймаут одного запуска ingest-activity (включая ретраи). Ingestion корпуса —
# операция длинная (эмбеддинги + запись в ES), поэтому окно широкое.
INGEST_START_TO_CLOSE_SECONDS = 900.0

# Таймаут одного запуска activity анализа тем (обход L1/L2 всего scope + LLM).
ANALYZE_START_TO_CLOSE_SECONDS = 1800.0


@beartype
async def connect_temporal(settings: TemporalSettings | None = None) -> Client:
    """Подключиться к Temporal Service (dev-server по умолчанию) с pydantic-конвертером."""
    cfg = settings if settings is not None else temporal_settings()
    return await Client.connect(
        cfg.address,
        namespace=cfg.namespace,
        data_converter=pydantic_data_converter,
    )


@beartype
def workflow_id_for(batch_id: str) -> str:
    """Детерминированный Workflow ID батча (основа первичного дедупа)."""
    return f"ingest-{batch_id}"


@beartype
def ingest_request(settings: TemporalSettings, *, folder: str, batch_id: str) -> IngestRequest:
    """Собрать `IngestRequest` с политикой Activity из настроек лабы."""
    return IngestRequest(
        folder=folder,
        batch_id=batch_id,
        policy=ActivityPolicy(
            maximum_attempts=settings.activity_max_attempts,
            heartbeat_seconds=settings.heartbeat_seconds,
            start_to_close_seconds=INGEST_START_TO_CLOSE_SECONDS,
        ),
    )


@beartype
async def start_ingest(
    client: Client,
    settings: TemporalSettings,
    *,
    folder: str,
    batch_id: str,
) -> WorkflowHandle[IngestWorkflow, IngestSummary]:
    """Запустить `IngestWorkflow` с дедупом по Temporal ID.

    Повторный вызов при *running* run вернёт существующий (исполнение не дублируется);
    после закрытого успешного run поднимет `WorkflowAlreadyStartedError`.
    """
    request = ingest_request(settings, folder=folder, batch_id=batch_id)
    return await client.start_workflow(
        IngestWorkflow.run,
        request,
        id=workflow_id_for(batch_id),
        task_queue=settings.task_queue,
        id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
    )


@beartype
def report_workflow_id_for(period: str) -> str:
    """Детерминированный Workflow ID отчёта периода (`report-<period>`)."""
    return f"report-{period}"


@beartype
def current_period(moment: datetime | None = None) -> str:
    """Период отчёта `YYYY-MM-DDTHH:MM` (UTC) — строка для CLI/Schedule.

    Период формируется **вне** Workflow (клиент/CLI) и приходит входным аргументом:
    внутри Workflow `datetime.now()` запрещён (иначе retry дал бы другой период и
    второй отчёт).
    """
    now = moment if moment is not None else datetime.now(UTC)
    return now.strftime("%Y-%m-%dT%H:%M")


@beartype
def report_request(
    settings: TemporalSettings, *, period: str, start_to_close_seconds: float | None = None
) -> ReportRequest:
    """Собрать `ReportRequest` с политикой Activity из настроек лабы."""
    window = (
        start_to_close_seconds
        if start_to_close_seconds is not None
        else ANALYZE_START_TO_CLOSE_SECONDS
    )
    return ReportRequest(
        period=period,
        policy=ActivityPolicy(
            maximum_attempts=settings.activity_max_attempts,
            heartbeat_seconds=settings.heartbeat_seconds,
            start_to_close_seconds=window,
        ),
    )


@beartype
async def start_report(
    client: Client,
    settings: TemporalSettings,
    *,
    period: str,
) -> WorkflowHandle[TopicReportWorkflow, ReportRef]:
    """Запустить `TopicReportWorkflow` для периода с дедупом по Temporal ID.

    Повторный вызов при *running* run вернёт существующий; после закрытого успешного
    run поднимет `WorkflowAlreadyStartedError` (второго отчёта не будет). Дополнительно
    Activity публикации ставит durable-ключ `report:<period>`.
    """
    request = report_request(settings, period=period)
    return await client.start_workflow(
        TopicReportWorkflow.run,
        request,
        id=report_workflow_id_for(period),
        task_queue=settings.task_queue,
        id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
    )


__all__ = [
    "ANALYZE_START_TO_CLOSE_SECONDS",
    "INGEST_START_TO_CLOSE_SECONDS",
    "connect_temporal",
    "current_period",
    "ingest_request",
    "report_request",
    "report_workflow_id_for",
    "start_ingest",
    "start_report",
    "workflow_id_for",
]
