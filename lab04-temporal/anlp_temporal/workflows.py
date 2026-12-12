"""M2 — Workflow авто-ингеста (`IngestWorkflow`).

Workflow **только координирует**: он не пишет на диск, не ходит в LLM/ES и не
импортирует `anlp_*` (иначе sandbox Temporal сломает детерминизм). Весь I/O живёт в
`activities.py`; через Temporal history идут лишь `IngestRequest`/`IngestSummary`
(мелкие pydantic-контракты из `contracts.py`).

Политика Activity (retries/timeouts/heartbeat) приходит в самом `IngestRequest` —
Workflow детерминирован и не читает окружение. Вызов идёт **по имени-строке**
(`INGEST_ACTIVITY_NAME`), чтобы не тянуть `activities.py` внутрь sandbox.

Дедуп — на уровне клиента (`client.py`): `USE_EXISTING` (running) + `REJECT_DUPLICATE`
(закрытый успешный run); повторная обработка закрытого упавшего run — через rescan
детектора (durable-ключ ставит Activity после успеха).
"""

from __future__ import annotations

from datetime import timedelta
from typing import cast

from beartype import beartype
from temporalio import workflow
from temporalio.common import RetryPolicy

from anlp_temporal.contracts import (
    INGEST_ACTIVITY_NAME,
    IngestRequest,
    IngestSummary,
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


__all__ = ["IngestWorkflow"]
