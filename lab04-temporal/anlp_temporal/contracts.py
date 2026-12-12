"""Pydantic-контракты Lab 04 для входа/выхода Workflow.

Модуль **sandbox-safe**: он импортирует только `pydantic`, без `langchain`,
`elasticsearch` и `anlp_*`. Поэтому его читают и `workflows.py` (внутри sandbox
Temporal), и `activities.py` (весь I/O — там). Так границы Temporal history
соблюдены: через Workflow идут только ID и небольшое metadata, а крупные тексты и
отчёты живут в файлах и артефактах.

Сериализация: Temporal умеет превращать pydantic-модели в JSON через
`temporalio.contrib.pydantic.pydantic_data_converter` (подключается в M2 на
клиенте/воркере). Здесь важны только сами модели — они не содержат крупных полей.
"""

from __future__ import annotations

from typing import Literal

from beartype import beartype
from pydantic import BaseModel, ConfigDict, Field

# Статус завершения Workflow отчёта (ТЗ: partial при лимите/ошибке).
ReportStatus = Literal["completed", "partial"]

# Статус завершения Workflow ингеста.
IngestStatus = Literal["completed", "partial", "failed"]

# Имя Activity ингеста: Workflow вызывает её по имени-строке, чтобы не импортировать
# `activities.py` (langchain/ES/anlp_*) внутрь sandbox.
INGEST_ACTIVITY_NAME = "ingest_activity"


class ActivityPolicy(BaseModel):
    """Политика Activity (retries/timeouts/heartbeat), передаваемая в workflow-задании.

    Workflow — **sandbox-safe** и не читает `.env`/настройки, поэтому числа политики
    приходят из `TemporalSettings` через `IngestRequest` (клиент/CLI). Через Temporal
    history идут только три небольших числа — границы payload не нарушаются.
    """

    model_config = ConfigDict(frozen=True)

    maximum_attempts: int = Field(default=3, ge=1, description="Конечное число попыток Activity")
    heartbeat_seconds: float = Field(default=30.0, gt=0, description="Таймаут heartbeat Activity")
    start_to_close_seconds: float = Field(
        default=900.0, gt=0, description="Таймаут одного запуска Activity (включая retries)"
    )


class IngestRequest(BaseModel):
    """Вход `IngestWorkflow`: папка новых файлов, id батча и политика Activity.

    `batch_id` — хэш набора файлов (детектор M1), попадает в Temporal Workflow ID
    (`ingest-<batch_id>`) и в durable-ключ (`ingest:<batch_id>`). `policy` задаёт
    конечные ретраи/timeouts/heartbeat Activity.
    """

    model_config = ConfigDict(frozen=True)

    folder: str = Field(description="Папка новых файлов внутри workspace (напр. workspace/input)")
    batch_id: str = Field(description="Детерминированный хэш набора файлов батча")
    policy: ActivityPolicy = Field(
        default_factory=ActivityPolicy, description="Политика Activity (retries/timeouts/heartbeat)"
    )


class IngestSummary(BaseModel):
    """Выход `IngestWorkflow`: сколько документов/фрагментов записано и статус."""

    model_config = ConfigDict(frozen=True)

    documents: int = Field(ge=0, description="Число проиндексированных документов L0")
    fragments: int = Field(ge=0, description="Число записанных фрагментов L2")
    batch_id: str = Field(description="id батча, с которым работал Workflow")
    status: IngestStatus = Field(default="completed", description="Статус завершения")


class ReportRef(BaseModel):
    """Выход `TopicReportWorkflow`: ссылка на опубликованный отчёт (без текста).

    Сам markdown-отчёт лежит в файле `path`; в Temporal history уходит только
    ссылка и счётчики покрытия (границы payload).
    """

    model_config = ConfigDict(frozen=True)

    report_id: str = Field(description="Стабильный id отчёта = sha1(period)")
    path: str = Field(description="Путь к файлу отчёта, напр. _reports/topics_<period>.md")
    period: str = Field(description="Период отчёта (строка, сформированная Schedule/CLI)")
    documents_covered: int = Field(ge=0, description="Сколько документов попало в анализ")
    documents_total: int = Field(ge=0, description="Сколько документов было в scope")
    status: ReportStatus = Field(default="completed", description="completed | partial")


@beartype
def ingest_batch_key(batch_id: str) -> str:
    """Durable-ключ батча ингеста (ставит Activity после успеха, читает детектор)."""
    return f"ingest:{batch_id}"


@beartype
def report_period_key(period: str) -> str:
    """Durable-ключ отчёта периода (ставит Activity после публикации)."""
    return f"report:{period}"


__all__ = [
    "INGEST_ACTIVITY_NAME",
    "ActivityPolicy",
    "IngestRequest",
    "IngestStatus",
    "IngestSummary",
    "ReportRef",
    "ReportStatus",
    "ingest_batch_key",
    "report_period_key",
]
