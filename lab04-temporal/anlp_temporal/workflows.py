"""Workflows Lab 04: авто-ингест (`IngestWorkflow`) и отчёты по темам (`TopicReportWorkflow`).

Workflow **только координирует**: они не пишут на диск, не ходят в LLM/ES и не
импортируют `anlp_*` (иначе sandbox Temporal сломает детерминизм). Весь I/O живёт в
`activities.py`; через Temporal history идут лишь мелкие pydantic-контракты из
`contracts.py`.

Политика Activity (retries/timeouts/heartbeat) приходит в самом запросе —
Workflow детерминирован и не читает окружение. Вызовы идут **по имени-строке**
(`INGEST_ACTIVITY_NAME`/`FREEZE_SCOPE_ACTIVITY_NAME`/`ANALYZE_ACTIVITY_NAME`/
`PUBLISH_REPORT_ACTIVITY_NAME`), чтобы не тянуть `activities.py` внутрь sandbox.

Дедуп — на уровне клиента (`client.py`): `USE_EXISTING` (running) + `REJECT_DUPLICATE`
(закрытый успешный run); повторная обработка закрытого упавшего run — через rescan
детектора (durable-ключ ставит Activity после успеха). `TopicReportWorkflow`
дополнительно не вычисляет период через `datetime.now()`: период приходит входным
аргументом (Schedule/CLI), иначе берётся детерминированный `workflow.now()`.
"""

from __future__ import annotations

from datetime import timedelta
from typing import cast

from beartype import beartype
from temporalio import workflow
from temporalio.common import RetryPolicy

from anlp_temporal.contracts import (
    ANALYZE_ACTIVITY_NAME,
    FREEZE_SCOPE_ACTIVITY_NAME,
    INGEST_ACTIVITY_NAME,
    PUBLISH_REPORT_ACTIVITY_NAME,
    ActivityPolicy,
    AnalyzeRequest,
    IngestRequest,
    IngestSummary,
    ReportDraft,
    ReportRef,
    ReportRequest,
    ReportScope,
)


@workflow.defn
class IngestWorkflow:
    """Авто-ингест одного batch: вызвать `ingest_activity` с конечными ретраями."""

    @workflow.run
    @beartype
    async def run(self, request: IngestRequest) -> IngestSummary:
        """Выполнить Activity ингеста и вернуть сводку.

        `start_to_close_timeout`/`heartbeat_timeout`/`retry_policy` берутся из
        политики запроса: без `heartbeat_timeout` убийство Worker'а ждало бы весь
        `start_to_close_timeout`, и рестарт демонстрировался бы невоспроизводимо долго.
        """
        policy = request.policy
        summary = await workflow.execute_activity(
            INGEST_ACTIVITY_NAME,
            request,
            result_type=IngestSummary,
            start_to_close_timeout=timedelta(seconds=policy.start_to_close_seconds),
            heartbeat_timeout=timedelta(seconds=policy.heartbeat_seconds),
            retry_policy=RetryPolicy(maximum_attempts=policy.maximum_attempts),
        )
        return cast(IngestSummary, summary)


@beartype
def _start_to_close(policy: ActivityPolicy) -> timedelta:
    """Таймаут одного запуска Activity из политики запроса."""
    return timedelta(seconds=policy.start_to_close_seconds)


@beartype
def _heartbeat_timeout(policy: ActivityPolicy) -> timedelta:
    """Таймаут heartbeat Activity из политики запроса."""
    return timedelta(seconds=policy.heartbeat_seconds)


@beartype
def _retry_policy(policy: ActivityPolicy) -> RetryPolicy:
    """Конечная политика ретраев Activity из политики запроса."""
    return RetryPolicy(maximum_attempts=policy.maximum_attempts)


@workflow.defn
class TopicReportWorkflow:
    """Отчёт по темам: заморозка scope → анализ → публикация (Task 2).

    `period` приходит входным аргументом (Schedule/CLI). Если он пуст, Workflow берёт
    детерминированный fallback `workflow.now()` — **не** `datetime.now()`, иначе retry
    дал бы другой период и второй отчёт. Цепочка из трёх Activity:
    `freeze_scope_activity` → `analyze_activity` → `publish_report_activity`; между
    шагами идут только ID и лёгкие ссылки (черновик отчёта — в файле).
    """

    @workflow.run
    @beartype
    async def run(self, request: ReportRequest) -> ReportRef:
        """Заморозить scope, проанализировать темы и опубликовать отчёт."""
        period = request.period or workflow.now().strftime("%Y-%m-%dT%H:%M")
        policy = request.policy
        scope = await workflow.execute_activity(
            FREEZE_SCOPE_ACTIVITY_NAME,
            period,
            result_type=ReportScope,
            start_to_close_timeout=_start_to_close(policy),
            heartbeat_timeout=_heartbeat_timeout(policy),
            retry_policy=_retry_policy(policy),
        )
        draft = await workflow.execute_activity(
            ANALYZE_ACTIVITY_NAME,
            AnalyzeRequest(period=period, scope=scope, policy=policy),
            result_type=ReportDraft,
            start_to_close_timeout=_start_to_close(policy),
            heartbeat_timeout=_heartbeat_timeout(policy),
            retry_policy=_retry_policy(policy),
        )
        ref = await workflow.execute_activity(
            PUBLISH_REPORT_ACTIVITY_NAME,
            args=[ReportRequest(period=period, policy=policy), draft],
            result_type=ReportRef,
            start_to_close_timeout=_start_to_close(policy),
            heartbeat_timeout=_heartbeat_timeout(policy),
            retry_policy=_retry_policy(policy),
        )
        return cast(ReportRef, ref)


__all__ = ["IngestWorkflow", "TopicReportWorkflow"]
