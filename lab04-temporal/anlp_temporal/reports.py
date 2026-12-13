"""M3 — отчёты по темам: заморозка scope, публикация, реестр `_reports/index.json`.

Отчёт живёт **отдельно** от входных данных анализа:

- файл `workspace/data/_reports/topics_<period>.md` — сам markdown-отчёт;
- запись в **отдельном** индексе `anlp_l0_reports` по `_id = report_id = sha1(period)`
  (идемпотентный upsert: повтор публикации перезаписывает ту же запись);
- `_reports/index.json` — история отчётов и указатель `latest` («запись в структуре
  корпуса»): отчёт открывается с L0 через CLI `reports`/`reports-open`.

Почему **не** в `anlp_l0`: отчёт стал бы входным документом анализа и нарушил бы
ТЗ Lab 04:509 («отчёты исключены из входных данных»). `anlp_l0_reports` + `index.json`
дают «entry in corpus structure» (ТЗ:536), не засоряя корпус. Анализ читает scope из
`anlp_l0` (отчётов там нет) через `elastic_backend` Lab 03; ингест дополнительно
исключает `_reports/` аддитивным `exclude_dirs`.

`freeze_scope` фиксирует список `document_id` **в начале** run: retry/re-run видят один
и тот же scope, даже если корпус вырос между попытками. `corpus_hash` — sha1
отсортированного списка ID.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, cast, runtime_checkable

from beartype import beartype

from anlp_core.es import es_client
from anlp_nav.config import nav_settings
from anlp_nav.es_backend import elastic_backend
from anlp_nav.schemas import CorpusDocument
from anlp_temporal.config import TemporalSettings
from anlp_temporal.contracts import ReportRef, ReportScope, ReportStatus

# Имя файла-реестра отчётов внутри папки `_reports`.
REPORT_INDEX_NAME = "index.json"


@runtime_checkable
class ReportIndexClient(Protocol):
    """Структурный контракт ES-клиента для публикации отчёта (позволяет подменить)."""

    def index(self, *, index: str, id: str, document: dict[str, object]) -> object: ...


@runtime_checkable
class ScopeBackend(Protocol):
    """Структурный контракт бэкенда L0 для заморозки scope (`list_l0`)."""

    def list_l0(
        self, *, page: int, page_size: int, complete: bool, cursor: str | None,
    ) -> tuple[list[CorpusDocument], int, str | None]: ...


@beartype
def _now_iso() -> str:
    """Текущее время в ISO-формате (UTC)."""
    return datetime.now(UTC).isoformat()


@beartype
def report_id_for(period: str) -> str:
    """Стабильный `report_id` = sha1(period) (основа идемпотентного upsert)."""
    return hashlib.sha1(period.encode("utf-8")).hexdigest()[:32]


@beartype
def corpus_hash_for(document_ids: Sequence[str]) -> str:
    """Хэш замороженного scope — sha1 отсортированного списка `document_id`."""
    digest = hashlib.sha1()
    for document_id in sorted(document_ids):
        digest.update(document_id.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()[:32]


@beartype
def report_relative_path(settings: TemporalSettings, period: str) -> str:
    """Относительный путь файла отчёта (`_reports/topics_<period>.md`)."""
    return f"{settings.reports_dir}/topics_{period}.md"


@beartype
def report_file_path(settings: TemporalSettings, period: str) -> Path:
    """Абсолютный путь файла отчёта (`workspace/data/_reports/topics_<period>.md`)."""
    return settings.reports_path / f"topics_{period}.md"


@beartype
def index_file_path(settings: TemporalSettings) -> Path:
    """Путь к реестру отчётов `_reports/index.json`."""
    return settings.reports_path / REPORT_INDEX_NAME


@beartype
def freeze_scope(
    settings: TemporalSettings, *, backend: ScopeBackend | None = None
) -> ReportScope:
    """Заморозить scope анализа: отсортированные `document_id` из L0 `anlp_l0`.

    По умолчанию читает L0 через `elastic_backend` Lab 03 (отчёты туда не входят).
    `backend` можно передать явно (тесты: `MemoryBackend`). Пустой корпус даёт пустой
    scope — Workflow тогда публикует `partial`-отчёт.
    """
    source = backend if backend is not None else elastic_backend(nav_settings(base=settings.base))
    documents, _total, _cursor = source.list_l0(
        page=1, page_size=1, complete=True, cursor=None
    )
    document_ids = tuple(sorted(doc.document_id for doc in documents))
    return ReportScope(document_ids=document_ids, corpus_hash=corpus_hash_for(document_ids))


@beartype
def load_index(settings: TemporalSettings) -> dict[str, Any]:
    """Прочитать `_reports/index.json` (или пустой реестр, если файла нет)."""
    path = index_file_path(settings)
    if not path.exists():
        return {"latest": "", "reports": []}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return {"latest": "", "reports": []}
    data = cast(dict[str, Any], raw)
    reports = data.get("reports")
    return {
        "latest": str(data.get("latest", "")),
        "reports": reports if isinstance(reports, list) else [],
    }


@beartype
def _write_index(settings: TemporalSettings, index: dict[str, Any]) -> None:
    """Записать реестр отчётов (стабильный pretty-JSON с кириллицей)."""
    path = index_file_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


@beartype
def update_index(settings: TemporalSettings, entry: dict[str, Any]) -> dict[str, Any]:
    """Добавить/обновить запись отчёта в реестре и обновить указатель `latest`.

    Идемпотентно по `report_id`: повторная публикация того же периода заменяет запись,
    а не плодит дубль (история сохраняется в порядке добавления).
    """
    index = load_index(settings)
    report_id = str(entry["report_id"])
    reports = [item for item in cast(list[dict[str, Any]], index["reports"]) if item.get("report_id") != report_id]
    reports.append(entry)
    updated: dict[str, Any] = {"latest": report_id, "reports": reports}
    _write_index(settings, updated)
    return updated


@beartype
def publish_report(
    settings: TemporalSettings,
    *,
    period: str,
    title: str,
    markdown: str,
    corpus_hash: str,
    documents_covered: int,
    documents_total: int,
    status: ReportStatus,
    client: ReportIndexClient | None = None,
) -> ReportRef:
    """Опубликовать отчёт: файл + upsert `anlp_l0_reports` + `_reports/index.json`.

    Порядок: сначала файл и индекс, затем реестр — durable-ключ `report:<period>` ставит
    вызывающая Activity **после** этого вызова. Повторный вызов идемпотентен: файл
    перезаписывается, запись в ES — по тому же `_id=report_id`, запись в реестре
    заменяется. Возвращает лёгкий `ReportRef` (без текста).
    """
    report_id = report_id_for(period)
    relative_path = report_relative_path(settings, period)
    file_path = report_file_path(settings, period)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(markdown, encoding="utf-8")

    created_at = _now_iso()
    document: dict[str, object] = {
        "report_id": report_id,
        "period": period,
        "path": relative_path,
        "title": title,
        "created_at": created_at,
        "documents_covered": documents_covered,
        "documents_total": documents_total,
        "status": status,
        "corpus_hash": corpus_hash,
    }
    index_client = client if client is not None else cast(ReportIndexClient, es_client(settings.base))
    index_client.index(index=settings.index_reports, id=report_id, document=document)

    update_index(
        settings,
        {
            "report_id": report_id,
            "period": period,
            "path": relative_path,
            "title": title,
            "created_at": created_at,
            "documents_covered": documents_covered,
            "documents_total": documents_total,
            "status": status,
        },
    )
    return ReportRef(
        report_id=report_id,
        path=relative_path,
        period=period,
        documents_covered=documents_covered,
        documents_total=documents_total,
        status=status,
    )


@beartype
def reports_list(settings: TemporalSettings) -> dict[str, Any]:
    """Реестр отчётов для CLI `reports` (история + указатель `latest`)."""
    return load_index(settings)


@beartype
def reports_open(settings: TemporalSettings, report_id: str) -> str | None:
    """Прочитать markdown-отчёт по `report_id` из реестра (для CLI `reports-open`).

    Возвращает `None`, если отчёт не найден. Путь берётся из реестра, поэтому
    открытие идёт «с L0» — через структуру корпуса, а не по угадыванию имени файла.
    """
    index = load_index(settings)
    for item in cast(list[dict[str, Any]], index["reports"]):
        if item.get("report_id") != report_id:
            continue
        path = settings.data_dir / str(item.get("path", ""))
        if not path.exists():
            return None
        return path.read_text(encoding="utf-8")
    return None


__all__ = [
    "REPORT_INDEX_NAME",
    "ReportIndexClient",
    "ScopeBackend",
    "corpus_hash_for",
    "freeze_scope",
    "index_file_path",
    "load_index",
    "publish_report",
    "report_file_path",
    "report_id_for",
    "report_relative_path",
    "reports_list",
    "reports_open",
    "update_index",
]
