"""M4: тесты автоматического ингеста, покрытия scope и corpus-level промпта.

Реальные прогоны M4 вскрыли три дефекта M1–M3, исправленные здесь и покрытые тестами:

1. `detect-watch` не запускал Workflow — «автоматический ингест» был ручным
   (`start-ingest`). Теперь `run_detect_watch` **сам** стартует `IngestWorkflow`
   с дедупом.
2. Покрытие scope считалось по финальным сообщениям, которые сворачивает
   компактификация (реальный прогон давал 1/14 при прочитанных 14 L1). Теперь
   покрытие берётся из `tool_result`-событий трейса.
3. `topic_review_prompt()` (corpus-level review) не использовался: анализ шёл под
   общим `main_prompt()` Lab 03. Теперь харнесс анализа собирается с нашим промптом.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

import pytest
from temporalio.testing import WorkflowEnvironment

import anlp_temporal.activities as activities
from anlp_temporal.activities import (
    AnalysisOutcome,
    IngestOutcome,
    coverage_from_trace,
    set_ingest_runner,
)
from anlp_temporal.cli import run_detect_watch
from anlp_temporal.client import workflow_id_for
from anlp_temporal.config import TemporalSettings
from anlp_temporal.contracts import ReportScope
from anlp_temporal.prompt import topic_review_prompt
from anlp_temporal.worker import build_worker

from .conftest import write_input


# --- 1. Автоматический ингест: detect-watch сам стартует Workflow ---


async def test_detect_watch_starts_ingest_workflow(
    temporal_env: WorkflowEnvironment,
    make_temporal_settings: Callable[..., TemporalSettings],
    lab_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`run_detect_watch` сам запускает `IngestWorkflow` на стабильный batch.

    Без ручного `start-ingest`: детектор видит файл в `input/`, стартует Workflow,
    Workflow завершается и возвращает `IngestSummary`. Это и есть Task 1 «без ручной
    команды».
    """
    target = temporal_env.client.service_client.config.target_host
    settings = make_temporal_settings(TEMPORAL_ADDRESS=target, TEMPORAL_TASK_QUEUE="q-watch")
    monkeypatch.setattr(activities, "temporal_settings", lambda: settings)
    write_input(lab_root, "note.md", "# Note\n\nbody")

    async def runner(cfg: TemporalSettings, folder: str, batch_id: str) -> IngestOutcome:
        return IngestOutcome(documents=1, fragments=2, status="completed")

    set_ingest_runner(runner)
    try:
        async with build_worker(temporal_env.client, settings, max_concurrent_activities=1):
            started = await run_detect_watch(settings, interval=0.1, max_batches=1)
            assert len(started) == 1
            assert started[0]["action"] == "ingest"
            assert started[0]["files"] == ["note.md"]
            # Workflow действительно создан и завершён (дедуп по ID).
            handle = temporal_env.client.get_workflow_handle(
                workflow_id_for(started[0]["batch_id"])
            )
            summary = await handle.result()
    finally:
        set_ingest_runner(None)

    assert summary["documents"] == 1


async def test_detect_watch_skips_processed_batch(
    temporal_env: WorkflowEnvironment,
    make_temporal_settings: Callable[..., TemporalSettings],
    lab_root: Path,
) -> None:
    """Обработанный batch не запускает второй Workflow (durable-ключ)."""
    from anlp_temporal.activities import open_state_store
    from anlp_temporal.contracts import ingest_batch_key
    from anlp_temporal.detect import STATE_TASK_ID, batch_id_for

    target = temporal_env.client.service_client.config.target_host
    settings = make_temporal_settings(TEMPORAL_ADDRESS=target, TEMPORAL_TASK_QUEUE="q-watch2")
    write_input(lab_root, "note.md", "# Note\n\nbody")
    store = open_state_store(settings)
    try:
        store.mark_operation(STATE_TASK_ID, ingest_batch_key(batch_id_for(["note.md"])))
    finally:
        store.close()

    async with build_worker(temporal_env.client, settings, max_concurrent_activities=1):
        started = await run_detect_watch(settings, interval=0.1, max_scans=2)
    assert started == []


# --- 2. Покрытие scope из трейса (устойчиво к компактификации) ---


def testcoverage_from_trace_reads_tool_results(tmp_path: Path) -> None:
    """`coverage_from_trace` собирает `document_id` из `tool_result`-событий."""
    from anlp_core.trace import Tracer

    a, b, c = "a" * 32, "b" * 32, "c" * 32
    tracer = Tracer(tmp_path, label="t")
    tracer.tool_result("l1_structure", "c1", json.dumps({"ok": True, "document_id": a}))
    tracer.tool_result("l2_read", "c2", json.dumps({"fragment": {"document_id": b}}))
    tracer.message("user", json.dumps({"document_id": c}))  # не tool_result

    found = coverage_from_trace(tracer)
    assert found == {a, b}


def testcoverage_from_trace_missing_file(tmp_path: Path) -> None:
    """Отсутствующий трейс даёт пустое покрытие (без падения)."""
    from anlp_core.trace import Tracer

    tracer = Tracer(tmp_path, label="absent")
    tracer.path.unlink(missing_ok=True)
    assert coverage_from_trace(tracer) == set()


# --- 3. Corpus-level промпт реально используется в анализе ---


def test_topic_review_prompt_is_corpus_level() -> None:
    """Промпт анализа — обзор корпуса (не «ответь на вопрос»), с периодом и safety."""
    prompt = topic_review_prompt(period="2026-12-13T02:00", documents_total=14)
    assert "2026-12-13T02:00" in prompt
    assert "14" in prompt
    assert "DATA_SAFETY" in prompt or "ДАННЫЕ" in prompt


async def test_analyze_runner_uses_scope_and_reports_coverage(
    temporal_settings_fixture: TemporalSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`run_analysis` считает покрытие по трейсу и ставит `completed` при полном scope.

    Подменяем только тяжёлую сборку харнесса: проверяем, что `run_analysis` читает
    покрытие из трейса (а не из финальных сообщений) и что полный scope даёт
    `completed`.
    """
    from langchain_core.messages import AIMessage

    from anlp_core.trace import Tracer
    from anlp_temporal.activities import run_analysis

    scope = ReportScope(
        document_ids=("a" * 32, "b" * 32),
        corpus_hash="h",
    )

    holder: dict[str, Any] = {}

    class _FakeHarness:
        async def run_turn(self, text: str, *, thread_id: str) -> dict[str, Any]:
            tracer = holder["tracer"]
            tracer.tool_result("l1_structure", "c1", json.dumps({"document_id": "a" * 32}))
            tracer.tool_result("l1_structure", "c2", json.dumps({"document_id": "b" * 32}))
            return {"messages": [AIMessage(content="# Отчёт\n\nтело")]}

    def _open_tracer(cfg: TemporalSettings, label: str, *, prefix: str = "ingest") -> Tracer:
        tracer = Tracer(cfg.base.traces_dir, label=f"{prefix}-{label}")
        holder["tracer"] = tracer
        return tracer
    async def _build(
        cfg: TemporalSettings,
        *,
        period: str,
        total: int,
        checkpointer: Any,
        tracer: Tracer,
    ) -> _FakeHarness:
        del cfg, period, total, checkpointer, tracer
        return _FakeHarness()

    class _Saver:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *exc: object) -> None:
            return None

    def _make_saver(*_args: object, **_kwargs: object) -> _Saver:
        return _Saver()

    monkeypatch.setattr(activities, "temporal_settings", lambda: temporal_settings_fixture)
    monkeypatch.setattr(activities, "open_tracer", _open_tracer)
    monkeypatch.setattr(activities, "_build_report_harness", _build)
    monkeypatch.setattr(activities, "open_checkpointer", _make_saver)

    outcome = await run_analysis(temporal_settings_fixture, "2026-12-13T02:00", scope)
    assert isinstance(outcome, AnalysisOutcome)
    assert outcome.documents_covered == 2
    assert outcome.documents_total == 2
    assert outcome.status == "completed"


def test_analyze_activity_fail_once_uses_durable_counter(
    temporal_settings_fixture: TemporalSettings,
) -> None:
    """`should_fail_once` — один раз на период (durable-ключ `analyze-fail:<period>`)."""
    from anlp_temporal.activities import should_fail_once

    fail_settings = temporal_settings_fixture.model_copy(update={"fail_analyze_once": True})
    period = f"p-{uuid4().hex[:8]}"
    assert should_fail_once(fail_settings, period) is True
    assert should_fail_once(fail_settings, period) is False
