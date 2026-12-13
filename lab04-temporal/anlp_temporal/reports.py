"""Topic reports: scope freeze, publication, and the `_reports/index.json` registry.

A report lives **separately** from the analysis input:

- the file `workspace/data/_reports/topics_<period>.md` — the markdown report itself;
- an entry in the **separate** index `anlp_l0_reports` keyed by
  `_id = report_id = sha1(period)` (idempotent upsert: re-publishing overwrites the same
  entry);
- `_reports/index.json` — the report history and a `latest` pointer (the "entry in the
  corpus structure"): a report opens from L0 via the `reports`/`reports-open` CLI commands.

Why **not** in `anlp_l0`: the report would become an analysis input document and violate the
rule that reports stay out of the analysis input. `anlp_l0_reports` plus `index.json` provide
the "entry in corpus structure" without polluting the corpus. The analysis reads the scope
from `anlp_l0` (which holds no reports) through the Lab 03 `elastic_backend`; ingestion
additionally excludes `_reports/` via the additive `exclude_dirs`.

`freeze_scope` fixes the `document_id` list **at the start** of the run: a retry/re-run sees
the same scope even if the corpus grew between attempts. `corpus_hash` is the sha1 of the
sorted ID list.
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

# The name of the report-registry file inside the `_reports` folder.
REPORT_INDEX_NAME = "index.json"


@runtime_checkable
class ReportIndexClient(Protocol):
    """The structural contract of the ES client for report publication (allows substitution)."""

    def index(self, *, index: str, id: str, document: dict[str, object]) -> object: ...


@runtime_checkable
class ScopeBackend(Protocol):
    """The structural contract of the L0 backend for the scope freeze (`list_l0`)."""

    def list_l0(
        self, *, page: int, page_size: int, complete: bool, cursor: str | None,
    ) -> tuple[list[CorpusDocument], int, str | None]: ...


@beartype
def _now_iso() -> str:
    """The current time in ISO format (UTC)."""
    return datetime.now(UTC).isoformat()


@beartype
def report_id_for(period: str) -> str:
    """The stable `report_id` = sha1(period) (the basis of the idempotent upsert)."""
    return hashlib.sha1(period.encode("utf-8")).hexdigest()[:32]


@beartype
def corpus_hash_for(document_ids: Sequence[str]) -> str:
    """The hash of the frozen scope — sha1 of the sorted `document_id` list."""
    digest = hashlib.sha1()
    for document_id in sorted(document_ids):
        digest.update(document_id.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()[:32]


@beartype
def report_relative_path(settings: TemporalSettings, period: str) -> str:
    """The relative path of the report file (`_reports/topics_<period>.md`)."""
    return f"{settings.reports_dir}/topics_{period}.md"


@beartype
def report_file_path(settings: TemporalSettings, period: str) -> Path:
    """The absolute path of the report file (`workspace/data/_reports/topics_<period>.md`)."""
    return settings.reports_path / f"topics_{period}.md"


@beartype
def index_file_path(settings: TemporalSettings) -> Path:
    """The path to the report registry `_reports/index.json`."""
    return settings.reports_path / REPORT_INDEX_NAME


@beartype
def freeze_scope(
    settings: TemporalSettings, *, backend: ScopeBackend | None = None
) -> ReportScope:
    """Freeze the analysis scope: the sorted `document_id` values from L0 `anlp_l0`.

    By default it reads L0 through the Lab 03 `elastic_backend` (which holds no reports).
    `backend` can be passed explicitly (tests: `MemoryBackend`). An empty corpus yields an
    empty scope — the Workflow then publishes a `partial` report.
    """
    source = backend if backend is not None else elastic_backend(nav_settings(base=settings.base))
    documents, _total, _cursor = source.list_l0(
        page=1, page_size=1, complete=True, cursor=None
    )
    document_ids = tuple(sorted(doc.document_id for doc in documents))
    return ReportScope(document_ids=document_ids, corpus_hash=corpus_hash_for(document_ids))


@beartype
def load_index(settings: TemporalSettings) -> dict[str, Any]:
    """Read `_reports/index.json` (or return an empty registry if the file is absent)."""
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
    """Write the report registry (stable pretty JSON with non-ASCII text preserved)."""
    path = index_file_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


@beartype
def update_index(settings: TemporalSettings, entry: dict[str, Any]) -> dict[str, Any]:
    """Add or update a report entry in the registry and refresh the `latest` pointer.

    Idempotent by `report_id`: re-publishing the same period replaces the entry instead of
    duplicating it (history is kept in insertion order).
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
    """Publish a report: the file, an `anlp_l0_reports` upsert, and `_reports/index.json`.

    Order: the file and index first, then the registry — the calling Activity sets the
    durable key `report:<period>` **after** this call. A repeat call is idempotent: the file
    is overwritten, the ES entry uses the same `_id=report_id`, and the registry entry is
    replaced. Returns a light `ReportRef` (no text).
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
    """The report registry for the `reports` CLI command (history plus the `latest` pointer)."""
    return load_index(settings)


@beartype
def reports_open(settings: TemporalSettings, report_id: str) -> str | None:
    """Read the markdown report by `report_id` from the registry (for the `reports-open` CLI).

    Returns `None` when the report is missing. The path comes from the registry, so opening
    works "from L0" through the corpus structure rather than by guessing a file name.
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
