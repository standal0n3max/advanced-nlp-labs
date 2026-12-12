"""M2: Activity ингеста — организация файлов, статус каталога, durable-ключ, heartbeat.

Тяжёлый `run_ingestion` Lab 03 подменяется фейком: проверяем именно обвязку Activity
(перемещение файлов, статус в `catalog.json`, ключ `ingest:<batch_id>`, heartbeat),
а не ingestion Lab 03 (он покрыт в своей лабе).
"""

from __future__ import annotations

from pathlib import Path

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
    IngestOutcome,
    ingest_activity,
    open_state_store,
    organize_files,
    register_corpus,
    resolve_folder,
    run_ingest,
    set_ingest_runner,
    unique_target,
)
from anlp_temporal.config import TemporalSettings
from anlp_temporal.contracts import ActivityPolicy, IngestRequest, ingest_batch_key
from anlp_temporal.detect import STATE_TASK_ID

from .conftest import write_input


@beartype
def _ingestion_result(documents: int, fragments: int) -> IngestionResult:
    """Фейковый результат Lab 03 ingestion."""
    return IngestionResult(
        documents=documents, fragments=fragments, skipped=0, levels=CorpusLevels([], [], [])
    )


@beartype
def _policy(heartbeat_seconds: float = 5.0) -> ActivityPolicy:
    """Короткая политика Activity, чтобы тесты шли быстро."""
    return ActivityPolicy(
        maximum_attempts=3,
        heartbeat_seconds=heartbeat_seconds,
        start_to_close_seconds=60.0,
    )


def test_unique_target_resolves_conflict(tmp_path: Path) -> None:
    """Конфликт имён решается суффиксом `-N`, существующие файлы не перезаписываются."""
    data = tmp_path / "data"
    data.mkdir()
    (data / "note.md").write_text("a", encoding="utf-8")
    assert unique_target(data, "note.md") == data / "note-1.md"
    (data / "note-1.md").write_text("b", encoding="utf-8")
    assert unique_target(data, "note.md") == data / "note-2.md"


def test_organize_files_moves_input_to_corpus(lab_root: Path) -> None:
    """Готовые файлы `input` перемещаются в корпус `data` (вход становится пустым)."""
    write_input(lab_root, "alpha.md", "# Alpha\n\ntext")
    write_input(lab_root, "beta.txt", "beta text")
    input_dir = lab_root / "workspace" / "input"
    data_dir = lab_root / "workspace" / "data"
    moved = organize_files(input_dir, data_dir)
    assert moved == ["alpha.md", "beta.txt"]
    assert list(input_dir.iterdir()) == []
    assert sorted(path.name for path in data_dir.iterdir()) == ["alpha.md", "beta.txt"]


def test_resolve_folder_rejects_escape(temporal_settings_fixture: TemporalSettings) -> None:
    """Побег из workspace в папке входа отклоняется (`safe_path`)."""
    with pytest.raises(PathEscapeError):
        resolve_folder(temporal_settings_fixture, "../outside")


def test_register_corpus_is_idempotent(
    lab_root: Path, temporal_settings_fixture: TemporalSettings
) -> None:
    """Повторная регистрация корпуса сохраняет `document_id` (нет дублей каталога)."""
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
    """Успешный ингест: файлы в корпусе, статус `indexed`, durable-ключ поставлен."""

    async def fake_run_ingestion(
        folder: Path,
        settings: Settings,
        *,
        chat_model: object | None = None,
        tracer: object | None = None,
        thread_id: str = "ingest",
    ) -> IngestionResult:
        assert folder == Path("input")  # путь относительно корня workspace
        return _ingestion_result(1, 3)

    write_input(lab_root, "doc.md", "# Doc\n\nbody")
    monkeypatch.setattr(activities, "run_ingestion", fake_run_ingestion)
    outcome = await run_ingest(temporal_settings_fixture, "input", "batch-1")
    assert outcome == IngestOutcome(documents=1, fragments=3, status="completed")
    catalog = Catalog(root_override=temporal_settings_fixture.workspace_root).load()
    assert len(catalog) == 1
    assert next(iter(catalog.values())).indexing_status == "indexed"
    store = open_state_store(temporal_settings_fixture)
    try:
        assert store.has_operation(STATE_TASK_ID, ingest_batch_key("batch-1"))
    finally:
        store.close()


async def test_run_ingest_failure_marks_error_without_key(
    lab_root: Path,
    temporal_settings_fixture: TemporalSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Падение ingestion: статус `error`, durable-ключ НЕ поставлен (rescan подхватит)."""

    async def failing_run_ingestion(
        folder: Path,
        settings: Settings,
        *,
        chat_model: object | None = None,
        tracer: object | None = None,
        thread_id: str = "ingest",
    ) -> IngestionResult:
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
    """Activity возвращает `IngestSummary` и шлёт heartbeat (для heartbeat_timeout)."""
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
    assert heartbeats  # хотя бы один heartbeat


async def test_ingest_activity_failure_propagates(
    temporal_settings_fixture: TemporalSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Падение runner'а выходит из Activity (Workflow применит retry-политику)."""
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
