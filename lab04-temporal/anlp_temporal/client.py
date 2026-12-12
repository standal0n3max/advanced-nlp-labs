"""M2 — клиент Temporal: подключение и запуск `IngestWorkflow` с дедупом.

Двухуровневая идемпотентность Task 1:

1. **Temporal ID** (этот модуль): Workflow ID = `ingest-<batch_id>`, политика
   `id_conflict_policy=USE_EXISTING` (повторный сигнал при *running* переиспользует
   тот же run) + `id_reuse_policy=REJECT_DUPLICATE` (после *закрытого успешного* run
   новый старт отклоняется — второго документа не будет). `USE_EXISTING` **не**
   покрывает закрытый *упавший* run — его переигрывает rescan детектора по durable-ключу.
2. **Durable-ключ в Activity** (`activities.py`): `ingest:<batch_id>` ставится после
   успешной записи L0/L1/L2 и статуса.

Клиент создаётся с `pydantic_data_converter`, чтобы `IngestRequest`/`IngestSummary`
ходили как pydantic-модели (границы payload — только ID и небольшие счётчики).
"""

from __future__ import annotations

from beartype import beartype
from temporalio.client import Client, WorkflowHandle
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.contrib.pydantic import pydantic_data_converter

from anlp_temporal.config import TemporalSettings, temporal_settings
from anlp_temporal.contracts import ActivityPolicy, IngestRequest, IngestSummary
from anlp_temporal.workflows import IngestWorkflow

# Таймаут одного запуска ingest-activity (включая ретраи). Ingestion корпуса —
# операция длинная (эмбеддинги + запись в ES), поэтому окно широкое.
INGEST_START_TO_CLOSE_SECONDS = 900.0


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


__all__ = [
    "INGEST_START_TO_CLOSE_SECONDS",
    "connect_temporal",
    "ingest_request",
    "start_ingest",
    "workflow_id_for",
]
