"""Topic reports: scope freeze, publication, and the `_reports/index.json` registry.

External dependencies are replaced with structural stubs (a fake ES client for the upsert, a
fake L0 backend for the scope freeze), so we test the report logic itself: a stable
`report_id`, idempotent publication, registry history, and opening a report "from L0" through
`index.json`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from anlp_nav.schemas import CorpusDocument
from anlp_temporal.config import TemporalSettings
from anlp_temporal.reports import (
    corpus_hash_for,
    freeze_scope,
    index_file_path,
    load_index,
    publish_report,
    report_file_path,
    report_id_for,
    report_relative_path,
    reports_list,
    reports_open,
    update_index,
)


class FakeReportES:
    """A minimal ES client stub: upsert by `_id` (idempotent overwrite)."""

    def __init__(self) -> None:
        self.docs: dict[tuple[str, str], dict[str, object]] = {}

    def index(self, *, index: str, id: str, document: dict[str, object]) -> None:
        self.docs[(index, id)] = document


class FakeScopeBackend:
    """A Lab 03 L0 backend stub: `list_l0` returns the given documents."""

    def __init__(self, document_ids: list[str]) -> None:
        self._ids = document_ids
        self.calls: list[bool] = []

    def list_l0(
        self, *, page: int, page_size: int, complete: bool, cursor: str | None
    ) -> tuple[list[CorpusDocument], int, str | None]:
        del page, page_size, cursor
        self.calls.append(complete)
        documents = [
            CorpusDocument(
                corpus_id="corpus",
                path=f"docs/{document_id}.md",
                title=document_id,
                document_id=document_id,
                content_hash=f"hash-{document_id}",
                category="docs",
                l1_pointer=document_id,
            )
            for document_id in self._ids
        ]
        return documents, len(documents), None


def test_report_id_is_stable_sha1_of_period() -> None:
    """`report_id` is deterministic by period (the basis of the idempotent upsert)."""
    first = report_id_for("2026-12-13T02:00")
    second = report_id_for("2026-12-13T02:00")
    assert first == second
    assert len(first) == 32
    assert first != report_id_for("2026-12-13T03:00")


def test_corpus_hash_is_order_independent() -> None:
    """The scope hash is independent of `document_id` order (the list is sorted)."""
    assert corpus_hash_for(["b", "a", "c"]) == corpus_hash_for(["c", "a", "b"])
    assert corpus_hash_for(["a"]) != corpus_hash_for(["a", "b"])


def test_freeze_scope_reads_l0_complete(temporal_settings_fixture: TemporalSettings) -> None:
    """The scope freeze: sorted `document_id` values from L0 and their hash."""
    backend = FakeScopeBackend(["doc-b", "doc-a"])
    scope = freeze_scope(temporal_settings_fixture, backend=backend)
    assert scope.document_ids == ("doc-a", "doc-b")
    assert scope.corpus_hash == corpus_hash_for(["doc-a", "doc-b"])
    assert backend.calls == [True]  # we read the full L0 listing


def test_freeze_scope_empty_corpus(temporal_settings_fixture: TemporalSettings) -> None:
    """An empty corpus yields an empty scope (the Workflow publishes a `partial` report)."""
    scope = freeze_scope(temporal_settings_fixture, backend=FakeScopeBackend([]))
    assert scope.document_ids == ()
    assert scope.corpus_hash == corpus_hash_for([])


def test_publish_report_writes_file_index_and_registry(
    lab_root: Path, temporal_settings_fixture: TemporalSettings
) -> None:
    """Publication: the `topics_<period>.md` file, an `anlp_l0_reports` upsert, and the registry."""
    fake = FakeReportES()
    ref = publish_report(
        temporal_settings_fixture,
        period="2026-12-13T02:00",
        title="Corpus topics",
        markdown="# Topics\n\nreport body",
        corpus_hash="deadbeef",
        documents_covered=2,
        documents_total=3,
        status="partial",
        client=fake,
    )
    assert ref.report_id == report_id_for("2026-12-13T02:00")
    assert ref.path == "_reports/topics_2026-12-13T02:00.md"
    assert ref.status == "partial"

    file_path = report_file_path(temporal_settings_fixture, "2026-12-13T02:00")
    assert file_path.read_text(encoding="utf-8") == "# Topics\n\nreport body"

    stored = fake.docs[(temporal_settings_fixture.index_reports, ref.report_id)]
    assert stored["period"] == "2026-12-13T02:00"
    assert stored["documents_covered"] == 2
    assert stored["documents_total"] == 3
    assert stored["status"] == "partial"

    index = load_index(temporal_settings_fixture)
    assert index["latest"] == ref.report_id
    assert len(index["reports"]) == 1
    assert index["reports"][0]["path"] == ref.path


def test_publish_report_is_idempotent(
    lab_root: Path, temporal_settings_fixture: TemporalSettings
) -> None:
    """Re-publishing the same period overwrites the entry instead of duplicating it."""
    fake = FakeReportES()
    for _ in range(2):
        publish_report(
            temporal_settings_fixture,
            period="2026-12-13T02:00",
            title="Corpus topics",
            markdown="body",
            corpus_hash="h",
            documents_covered=1,
            documents_total=1,
            status="completed",
            client=fake,
        )
    assert len(fake.docs) == 1
    index = load_index(temporal_settings_fixture)
    assert len(index["reports"]) == 1


def test_index_keeps_history_in_order(temporal_settings_fixture: TemporalSettings) -> None:
    """The registry keeps report history; `latest` points at the most recently added entry."""
    update_index(temporal_settings_fixture, {"report_id": "r1", "period": "p1"})
    update_index(temporal_settings_fixture, {"report_id": "r2", "period": "p2"})
    index = load_index(temporal_settings_fixture)
    assert index["latest"] == "r2"
    assert [item["report_id"] for item in index["reports"]] == ["r1", "r2"]
    # Updating an existing entry keeps order and does not duplicate it.
    update_index(temporal_settings_fixture, {"report_id": "r1", "period": "p1-updated"})
    updated = load_index(temporal_settings_fixture)
    assert [item["report_id"] for item in updated["reports"]] == ["r2", "r1"]
    assert updated["latest"] == "r1"


def test_load_index_defaults_when_missing(temporal_settings_fixture: TemporalSettings) -> None:
    """Without a registry file, `load_index` returns an empty structure (no crash)."""
    assert load_index(temporal_settings_fixture) == {"latest": "", "reports": []}
    assert not index_file_path(temporal_settings_fixture).exists()


def test_reports_list_and_open_roundtrip(
    lab_root: Path, temporal_settings_fixture: TemporalSettings
) -> None:
    """`reports_list` returns the registry, `reports_open` returns markdown by `report_id`."""
    fake = FakeReportES()
    ref = publish_report(
        temporal_settings_fixture,
        period="2026-12-13T05:00",
        title="Topics",
        markdown="# Report\n\ntext",
        corpus_hash="h",
        documents_covered=1,
        documents_total=1,
        status="completed",
        client=fake,
    )
    listed = reports_list(temporal_settings_fixture)
    assert listed["latest"] == ref.report_id
    assert reports_open(temporal_settings_fixture, ref.report_id) == "# Report\n\ntext"
    assert reports_open(temporal_settings_fixture, "unknown") is None


def test_reports_open_returns_none_when_file_missing(
    lab_root: Path, temporal_settings_fixture: TemporalSettings
) -> None:
    """When an entry exists but the file does not, `reports_open` returns `None` (no crash)."""
    update_index(
        temporal_settings_fixture,
        {"report_id": "ghost", "period": "p", "path": "_reports/topics_p.md"},
    )
    assert reports_open(temporal_settings_fixture, "ghost") is None


def test_report_relative_path_shape(temporal_settings_fixture: TemporalSettings) -> None:
    """The report's relative path is `_reports/topics_<period>.md`."""
    assert (
        report_relative_path(temporal_settings_fixture, "2026-12-13T02:00")
        == "_reports/topics_2026-12-13T02:00.md"
    )


def test_report_paths_are_inside_reports_dir(temporal_settings_fixture: TemporalSettings) -> None:
    """The report file and registry live inside the corpus `_reports` folder."""
    assert report_file_path(temporal_settings_fixture, "p").parent == temporal_settings_fixture.reports_path
    assert index_file_path(temporal_settings_fixture) == temporal_settings_fixture.reports_path / "index.json"


@pytest.mark.parametrize("status", ["completed", "partial"])
def test_publish_report_status_roundtrip(
    lab_root: Path, temporal_settings_fixture: TemporalSettings, status: str
) -> None:
    """The `completed`/`partial` status reaches the report entry."""
    fake = FakeReportES()
    ref = publish_report(
        temporal_settings_fixture,
        period=f"2026-12-13T06:00-{status}",
        title="Topics",
        markdown="body",
        corpus_hash="h",
        documents_covered=0,
        documents_total=0,
        status=status,  # type: ignore[arg-type]
        client=fake,
    )
    assert ref.status == status
    stored: dict[str, Any] = fake.docs[(temporal_settings_fixture.index_reports, ref.report_id)]
    assert stored["status"] == status
