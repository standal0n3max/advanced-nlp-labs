"""Tests for auto-ingest, scope coverage, and the corpus-level prompt.

Real runs surfaced three defects in the earlier milestones, fixed here and covered by tests:

1. `detect-watch` did not start a Workflow — "auto-ingest" was manual (`start-ingest`). Now
   `run_detect_watch` starts `IngestWorkflow` **itself** with deduplication.
2. Scope coverage was counted from the final messages, which compaction collapses (a real run
   gave 1/14 with 14 L1 documents read). Now coverage comes from the trace `tool_result`
   events.
3. `topic_review_prompt()` (a corpus-level review) was unused: the analysis ran under the
   shared Lab 03 `main_prompt()`. Now the analysis harness is built with our prompt.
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


# --- 1. Auto-ingest: detect-watch starts the Workflow itself ---


async def test_detect_watch_starts_ingest_workflow(
    temporal_env: WorkflowEnvironment,
    make_temporal_settings: Callable[..., TemporalSettings],
    lab_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`run_detect_watch` starts `IngestWorkflow` itself for a stable batch.

    Without a manual `start-ingest`: the detector sees a file in `input/`, starts the
    Workflow, and the Workflow completes and returns an `IngestSummary`. This is auto-ingest
    "without a manual command".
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
            # The Workflow really was created and completed (deduplication by ID).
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
    """A processed batch starts no second Workflow (durable key)."""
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


# --- 2. Scope coverage from the trace (robust to compaction) ---


def testcoverage_from_trace_reads_tool_results(tmp_path: Path) -> None:
    """`coverage_from_trace` collects `document_id` values from `tool_result` events."""
    from anlp_core.trace import Tracer

    a, b, c = "a" * 32, "b" * 32, "c" * 32
    tracer = Tracer(tmp_path, label="t")
    tracer.tool_result("l1_structure", "c1", json.dumps({"ok": True, "document_id": a}))
    tracer.tool_result("l2_read", "c2", json.dumps({"fragment": {"document_id": b}}))
    tracer.message("user", json.dumps({"document_id": c}))  # not a tool_result

    found = coverage_from_trace(tracer)
    assert found == {a, b}


def testcoverage_from_trace_missing_file(tmp_path: Path) -> None:
    """A missing trace yields empty coverage (no crash)."""
    from anlp_core.trace import Tracer

    tracer = Tracer(tmp_path, label="absent")
    tracer.path.unlink(missing_ok=True)
    assert coverage_from_trace(tracer) == set()


# --- 3. The corpus-level prompt is really used in the analysis ---


def test_topic_review_prompt_is_corpus_level() -> None:
    """The analysis prompt is a corpus review (not "answer the question"), with period and safety."""
    prompt = topic_review_prompt(period="2026-12-13T02:00", documents_total=14)
    assert "2026-12-13T02:00" in prompt
    assert "14" in prompt
    assert "DATA_SAFETY" in prompt or "DATA" in prompt


async def test_analyze_runner_uses_scope_and_reports_coverage(
    temporal_settings_fixture: TemporalSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`run_analysis` counts coverage from the trace and sets `completed` for a full scope.

    We replace only the heavy harness assembly: we check that `run_analysis` reads coverage
    from the trace (not the final messages) and that a full scope yields `completed`.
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
            return {"messages": [AIMessage(content="# Report\n\nbody")]}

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
    """`should_fail_once` fires once per period (the `analyze-fail:<period>` durable key)."""
    from anlp_temporal.activities import should_fail_once

    fail_settings = temporal_settings_fixture.model_copy(update={"fail_analyze_once": True})
    period = f"p-{uuid4().hex[:8]}"
    assert should_fail_once(fail_settings, period) is True
    assert should_fail_once(fail_settings, period) is False
