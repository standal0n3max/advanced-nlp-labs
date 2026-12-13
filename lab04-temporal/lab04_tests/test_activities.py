"""The ingest and report Activities: the wrapper without LLM/ES.

The heavy parts (Lab 03 ingestion, topic analysis, ES) are replaced with fakes, so we test the
Activity wrapper itself: file moves, the `catalog.json` status, durable keys, heartbeat, the
report draft file, and `partial` under `LAB04_FAIL_ANALYZE_ONCE`.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from beartype import beartype
from temporalio.testing import ActivityEnvironment

import anlp_temporal.activities as activities
from anlp_agent.catalog import Catalog
from anlp_core.config import Settings
from anlp_core.paths import PathEscapeError
from anlp_nav.ingest import IngestionResult
from anlp_nav.levels import CorpusLevels
from anlp_temporal.activities import (
    AnalysisOutcome,
    IngestOutcome,
    analyze_activity,
    freeze_scope_activity,
    ingest_activity,
    open_state_store,
    organize_files,
    publish_report_activity,
    register_corpus,
    report_draft_path,
    resolve_folder,
    run_ingest,
    set_analyze_runner,
    set_freeze_runner,
    set_ingest_runner,
    set_report_index_client,
    should_fail_once,
    unique_target,
)
from anlp_temporal.config import TemporalSettings
from anlp_temporal.contracts import (
    ActivityPolicy,
    AnalyzeRequest,
    IngestRequest,
    ReportDraft,
    ReportRequest,
    ReportScope,
    ingest_batch_key,
    report_period_key,
)
from anlp_temporal.detect import STATE_TASK_ID
from anlp_temporal.reports import corpus_hash_for, report_id_for

from .conftest import write_input
from .test_reports import FakeReportES


@beartype
def _ingestion_result(documents: int, fragments: int) -> IngestionResult:
    """A fake Lab 03 ingestion result."""
    return IngestionResult(
        documents=documents, fragments=fragments, skipped=0, levels=CorpusLevels([], [], [])
    )


@beartype
def _policy(heartbeat_seconds: float = 5.0) -> ActivityPolicy:
    """A short Activity policy so tests run fast."""
    return ActivityPolicy(
        maximum_attempts=3,
        heartbeat_seconds=heartbeat_seconds,
        start_to_close_seconds=60.0,
    )


def test_unique_target_resolves_conflict(tmp_path: Path) -> None:
    """A name conflict resolves with a `-N` suffix; existing files are never overwritten."""
    data = tmp_path / "data"
    data.mkdir()
    (data / "note.md").write_text("a", encoding="utf-8")
    assert unique_target(data, "note.md") == data / "note-1.md"
    (data / "note-1.md").write_text("b", encoding="utf-8")
    assert unique_target(data, "note.md") == data / "note-2.md"


def test_organize_files_moves_input_to_corpus(lab_root: Path) -> None:
    """Ready `input` files move into the corpus `data` (the input becomes empty)."""
    write_input(lab_root, "alpha.md", "# Alpha\n\ntext")
    write_input(lab_root, "beta.txt", "beta text")
    input_dir = lab_root / "workspace" / "input"
    data_dir = lab_root / "workspace" / "data"
    moved = organize_files(input_dir, data_dir)
    assert moved == ["alpha.md", "beta.txt"]
    assert list(input_dir.iterdir()) == []
    assert sorted(path.name for path in data_dir.iterdir()) == ["alpha.md", "beta.txt"]


def test_resolve_folder_rejects_escape(temporal_settings_fixture: TemporalSettings) -> None:
    """An escape from workspace in the input folder is rejected (`safe_path`)."""
    with pytest.raises(PathEscapeError):
        resolve_folder(temporal_settings_fixture, "../outside")


def test_register_corpus_is_idempotent(
    lab_root: Path, temporal_settings_fixture: TemporalSettings
) -> None:
    """Re-registering the corpus keeps `document_id` (no catalog duplicates)."""
    write_input(lab_root, "doc.md", "# Doc\n\nbody")
    organize_files(lab_root / "workspace" / "input", lab_root / "workspace" / "data")
    register_corpus(temporal_settings_fixture, status="indexed")
    first = Catalog(root_override=temporal_settings_fixture.workspace_root).load()
    register_corpus(temporal_settings_fixture, status="indexed")
    second = Catalog(root_override=temporal_settings_fixture.workspace_root).load()
    assert set(first) == set(second)
    assert len(second) == 1
    assert next(iter(second.values())).indexing_status == "indexed"


async def test_run_ingest_sets_key_and_status(
    lab_root: Path,
    temporal_settings_fixture: TemporalSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A successful ingest: files in the corpus, status `indexed`, durable key set.

    We also check the additive `exclude_dirs=("_reports",)`: the reports folder must not
    reach `anlp_l0`.
    """
    forwarded: list[tuple[str, ...]] = []

    async def fake_run_ingestion(
        folder: Path,
        settings: Settings,
        *,
        chat_model: object | None = None,
        tracer: object | None = None,
        thread_id: str = "ingest",
        exclude_dirs: tuple[str, ...] = (),
    ) -> IngestionResult:
        assert folder == Path("input")  # a path relative to the workspace root
        forwarded.append(exclude_dirs)
        return _ingestion_result(1, 3)

    write_input(lab_root, "doc.md", "# Doc\n\nbody")
    monkeypatch.setattr(activities, "run_ingestion", fake_run_ingestion)
    outcome = await run_ingest(temporal_settings_fixture, "input", "batch-1")
    assert outcome == IngestOutcome(documents=1, fragments=3, status="completed")
    assert forwarded == [(temporal_settings_fixture.reports_dir,)]
    assert temporal_settings_fixture.reports_dir == "_reports"
    catalog = Catalog(root_override=temporal_settings_fixture.workspace_root).load()
    assert len(catalog) == 1
    assert next(iter(catalog.values())).indexing_status == "indexed"
    store = open_state_store(temporal_settings_fixture)
    try:
        assert store.has_operation(STATE_TASK_ID, ingest_batch_key("batch-1"))
    finally:
        store.close()


def test_register_corpus_excludes_reports_dir(
    lab_root: Path, temporal_settings_fixture: TemporalSettings
) -> None:
    """`_reports/` is not registered in the corpus catalog (the service reports folder)."""
    write_input(lab_root, "doc.md", "# Doc\n\nbody")
    organize_files(lab_root / "workspace" / "input", lab_root / "workspace" / "data")
    reports_dir = temporal_settings_fixture.reports_path
    reports_dir.mkdir(parents=True, exist_ok=True)
    (reports_dir / "topics_x.md").write_text("# Topics", encoding="utf-8")
    count = register_corpus(temporal_settings_fixture, status="indexed")
    assert count == 1  # only doc.md, no report
    catalog = Catalog(root_override=temporal_settings_fixture.workspace_root).load()
    assert len(catalog) == 1


async def test_run_ingest_failure_marks_error_without_key(
    lab_root: Path,
    temporal_settings_fixture: TemporalSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An ingestion failure: status `error`, no durable key (rescan picks it up)."""

    async def failing_run_ingestion(
        folder: Path,
        settings: Settings,
        *,
        chat_model: object | None = None,
        tracer: object | None = None,
        thread_id: str = "ingest",
        exclude_dirs: tuple[str, ...] = (),
    ) -> IngestionResult:
        del folder, settings, chat_model, tracer, thread_id, exclude_dirs
        raise RuntimeError("ingest boom")

    write_input(lab_root, "doc.md", "# Doc\n\nbody")
    monkeypatch.setattr(activities, "run_ingestion", failing_run_ingestion)
    with pytest.raises(RuntimeError):
        await run_ingest(temporal_settings_fixture, "input", "batch-2")
    catalog = Catalog(root_override=temporal_settings_fixture.workspace_root).load()
    assert len(catalog) == 1
    assert next(iter(catalog.values())).indexing_status == "error"
    store = open_state_store(temporal_settings_fixture)
    try:
        assert not store.has_operation(STATE_TASK_ID, ingest_batch_key("batch-2"))
    finally:
        store.close()


async def test_ingest_activity_returns_summary_with_heartbeats(
    temporal_settings_fixture: TemporalSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Activity returns an `IngestSummary` and sends heartbeats (for heartbeat_timeout)."""
    monkeypatch.setattr(
        activities, "temporal_settings", lambda: temporal_settings_fixture
    )
    seen: list[str] = []

    async def runner(settings: TemporalSettings, folder: str, batch_id: str) -> IngestOutcome:
        seen.append(batch_id)
        return IngestOutcome(documents=4, fragments=9, status="completed")

    set_ingest_runner(runner)
    try:
        env = ActivityEnvironment()
        heartbeats: list[object] = []
        env.on_heartbeat = lambda *details: heartbeats.append(details)
        summary = await env.run(
            ingest_activity,
            IngestRequest(folder="input", batch_id="hb", policy=_policy()),
        )
    finally:
        set_ingest_runner(None)
    assert seen == ["hb"]
    assert summary.documents == 4
    assert summary.fragments == 9
    assert summary.status == "completed"
    assert heartbeats  # at least one heartbeat


async def test_ingest_activity_failure_propagates(
    temporal_settings_fixture: TemporalSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A runner failure escapes the Activity (the Workflow applies the retry policy)."""
    monkeypatch.setattr(
        activities, "temporal_settings", lambda: temporal_settings_fixture
    )

    async def runner(settings: TemporalSettings, folder: str, batch_id: str) -> IngestOutcome:
        raise RuntimeError("runner boom")

    set_ingest_runner(runner)
    try:
        env = ActivityEnvironment()
        with pytest.raises(RuntimeError):
            await env.run(
                ingest_activity,
                IngestRequest(folder="input", batch_id="x", policy=_policy()),
            )
    finally:
        set_ingest_runner(None)


# --- report Activities ---


def test_report_draft_path_shape(temporal_settings_fixture: TemporalSettings) -> None:
    """The report draft lives at `_reports/draft_<period>.md` (the large text stays out of history)."""
    path = report_draft_path(temporal_settings_fixture, "2026-12-13T02:00")
    assert path.name == "draft_2026-12-13T02:00.md"
    assert path.parent == temporal_settings_fixture.reports_path


async def test_freeze_scope_activity_uses_runner(
    temporal_settings_fixture: TemporalSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`freeze_scope_activity` returns the scope from the runner and sends a heartbeat."""
    monkeypatch.setattr(activities, "temporal_settings", lambda: temporal_settings_fixture)

    async def runner(settings: TemporalSettings) -> ReportScope:
        del settings
        return ReportScope(document_ids=("a", "b"), corpus_hash=corpus_hash_for(["a", "b"]))

    set_freeze_runner(runner)
    try:
        env = ActivityEnvironment()
        heartbeats: list[object] = []
        env.on_heartbeat = lambda *details: heartbeats.append(details)
        scope = await env.run(freeze_scope_activity, "2026-12-13T02:00")
    finally:
        set_freeze_runner(None)
    assert scope.document_ids == ("a", "b")
    assert heartbeats


async def test_analyze_activity_writes_draft_file(
    temporal_settings_fixture: TemporalSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`analyze_activity` writes the draft to a file and returns a light `ReportDraft`."""
    monkeypatch.setattr(activities, "temporal_settings", lambda: temporal_settings_fixture)
    seen: list[tuple[str, tuple[str, ...]]] = []

    async def runner(
        settings: TemporalSettings, period: str, scope: ReportScope
    ) -> AnalysisOutcome:
        del settings
        seen.append((period, scope.document_ids))
        return AnalysisOutcome(
            report_markdown="# Report\n\nreport body",
            title="Corpus topics",
            documents_covered=2,
            documents_total=2,
            status="completed",
        )

    set_analyze_runner(runner)
    try:
        env = ActivityEnvironment()
        heartbeats: list[object] = []
        env.on_heartbeat = lambda *details: heartbeats.append(details)
        scope = ReportScope(document_ids=("a", "b"), corpus_hash=corpus_hash_for(["a", "b"]))
        draft = await env.run(
            analyze_activity,
            AnalyzeRequest(period="2026-12-13T02:00", scope=scope, policy=_policy()),
        )
    finally:
        set_analyze_runner(None)

    assert seen == [("2026-12-13T02:00", ("a", "b"))]
    assert isinstance(draft, ReportDraft)
    assert draft.report_id == report_id_for("2026-12-13T02:00")
    assert draft.status == "completed"
    assert heartbeats
    # The report text is in the file (only the path reaches the history).
    draft_file = temporal_settings_fixture.data_dir / draft.draft_path
    assert draft_file.read_text(encoding="utf-8") == "# Report\n\nreport body"
    assert "report body" not in draft.model_dump_json()


async def test_analyze_activity_fail_once_then_succeeds(
    temporal_settings_fixture: TemporalSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`LAB04_FAIL_ANALYZE_ONCE=1`: the first call fails, the second passes (durable counter)."""
    fail_settings = temporal_settings_fixture.model_copy(update={"fail_analyze_once": True})
    monkeypatch.setattr(activities, "temporal_settings", lambda: fail_settings)
    period = f"2026-12-13T04:00-{uuid4().hex[:8]}"  # a unique period (a clean durable key)

    async def runner(
        settings: TemporalSettings, period: str, scope: ReportScope
    ) -> AnalysisOutcome:
        del settings, period, scope
        return AnalysisOutcome(
            report_markdown="body",
            title="Topics",
            documents_covered=0,
            documents_total=0,
            status="completed",
        )

    set_analyze_runner(runner)
    try:
        env = ActivityEnvironment()
        scope = ReportScope(document_ids=(), corpus_hash=corpus_hash_for([]))
        request = AnalyzeRequest(period=period, scope=scope, policy=_policy())
        with pytest.raises(RuntimeError, match="LAB04_FAIL_ANALYZE_ONCE"):
            await env.run(analyze_activity, request)
        draft = await env.run(analyze_activity, request)
        assert draft.period == period
    finally:
        set_analyze_runner(None)


def test_should_fail_once_flag_off(temporal_settings_fixture: TemporalSettings) -> None:
    """Without `LAB04_FAIL_ANALYZE_ONCE`, the hook never fires."""
    assert should_fail_once(temporal_settings_fixture, uuid4().hex) is False


def test_should_fail_once_only_first_call(temporal_settings_fixture: TemporalSettings) -> None:
    """The hook fires exactly once per period (a durable key)."""
    fail_settings = temporal_settings_fixture.model_copy(update={"fail_analyze_once": True})
    period = f"p-{uuid4().hex[:8]}"
    assert should_fail_once(fail_settings, period) is True
    assert should_fail_once(fail_settings, period) is False
    assert should_fail_once(fail_settings, f"other-{uuid4().hex[:8]}") is True


async def test_publish_report_activity_sets_key(
    temporal_settings_fixture: TemporalSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`publish_report_activity`: file + index + registry and the `report:<period>` durable key."""
    monkeypatch.setattr(activities, "temporal_settings", lambda: temporal_settings_fixture)
    fake = FakeReportES()
    set_report_index_client(fake)
    try:
        draft_path = report_draft_path(temporal_settings_fixture, "2026-12-13T05:00")
        draft_path.parent.mkdir(parents=True, exist_ok=True)
        draft_path.write_text("# Topics\n\nbody", encoding="utf-8")
        draft = ReportDraft(
            report_id=report_id_for("2026-12-13T05:00"),
            period="2026-12-13T05:00",
            title="Corpus topics",
            draft_path="_reports/draft_2026-12-13T05:00.md",
            corpus_hash=corpus_hash_for([]),
            documents_covered=1,
            documents_total=2,
            status="partial",
        )
        env = ActivityEnvironment()
        ref = await env.run(
            publish_report_activity,
            ReportRequest(period="2026-12-13T05:00", policy=_policy()),
            draft,
        )
    finally:
        set_report_index_client(None)

    assert ref.status == "partial"
    assert ref.documents_covered == 1
    file_path = temporal_settings_fixture.reports_path / "topics_2026-12-13T05:00.md"
    assert file_path.read_text(encoding="utf-8") == "# Topics\n\nbody"
    assert (temporal_settings_fixture.index_reports, ref.report_id) in fake.docs
    store = open_state_store(temporal_settings_fixture)
    try:
        assert store.has_operation(STATE_TASK_ID, report_period_key("2026-12-13T05:00"))
    finally:
        store.close()
