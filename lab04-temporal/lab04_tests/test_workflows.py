"""The ingest and report Workflows on a real Temporal dev-server.

Activity runners are replaced with light ones, so Workflow/Activity are checked without
LLM/ES while Temporal itself, the sandbox, pydantic serialization, and ID policies are real.
We also check that `workflows.py` is sandbox-safe (a clean subprocess pulls no `anlp_*`).
"""

from __future__ import annotations

import subprocess
import sys
from uuid import uuid4

import pytest
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

import anlp_temporal.activities as activities
from anlp_temporal.activities import (
    AnalysisOutcome,
    IngestOutcome,
    ingest_activity,
    set_analyze_runner,
    set_freeze_runner,
    set_ingest_runner,
    set_report_index_client,
)
from anlp_temporal.client import (
    ingest_request,
    report_request,
    report_workflow_id_for,
    workflow_id_for,
)
from anlp_temporal.config import TemporalSettings
from anlp_temporal.contracts import IngestRequest, ReportScope
from anlp_temporal.reports import corpus_hash_for, load_index
from anlp_temporal.worker import build_worker
from anlp_temporal.workflows import IngestWorkflow, TopicReportWorkflow

from .test_reports import FakeReportES


def test_workflows_module_is_sandbox_safe() -> None:
    """`workflows` pulls no langchain/ES/anlp_* (otherwise the sandbox breaks determinism).

    The check runs in a clean subprocess: the shared pytest process may already have imported
    `anlp_*` from other tests, so the main process's `sys.modules` is not usable.
    """
    code = (
        "import sys, anlp_temporal.workflows as w;"
        "forbidden = ('langchain', 'langchain_core', 'elasticsearch', 'anlp_agent',"
        " 'anlp_nav', 'anlp_harness', 'anlp_temporal.activities');"
        "loaded = [n for n in forbidden if any(m == n or m.startswith(n + '.') for m in sys.modules)];"
        "print(','.join(loaded))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "", result.stdout


async def test_ingest_workflow_runs_activity(
    temporal_env: WorkflowEnvironment,
    temporal_settings_fixture: TemporalSettings,
) -> None:
    """The Workflow calls the Activity, gets an `IngestSummary`, and sets no durable key."""
    seen: list[tuple[str, str]] = []

    async def runner(settings: TemporalSettings, folder: str, batch_id: str) -> IngestOutcome:
        seen.append((folder, batch_id))
        return IngestOutcome(documents=2, fragments=5, status="completed")

    set_ingest_runner(runner)
    try:
        async with build_worker(temporal_env.client, temporal_settings_fixture):
            request = ingest_request(
                temporal_settings_fixture, folder="input", batch_id="abc123"
            )
            handle = await temporal_env.client.start_workflow(
                IngestWorkflow.run,
                request,
                id=workflow_id_for("abc123"),
                task_queue=temporal_settings_fixture.task_queue,
            )
            summary = await handle.result()
        assert seen == [("input", "abc123")]
        assert summary.batch_id == "abc123"
        assert summary.documents == 2
        assert summary.fragments == 5
        assert summary.status == "completed"
        # The Workflow itself sets no durable key (the Activity does, after success).
        assert not (
            temporal_settings_fixture.base.runtime_dir / "task_state.sqlite"
        ).exists()
    finally:
        set_ingest_runner(None)


async def test_use_existing_reuses_running_run(
    temporal_env: WorkflowEnvironment,
    temporal_settings_fixture: TemporalSettings,
) -> None:
    """A repeat start while the run is running reuses it (no second document)."""
    calls: list[str] = []

    async def runner(settings: TemporalSettings, folder: str, batch_id: str) -> IngestOutcome:
        calls.append(batch_id)
        return IngestOutcome(documents=1, fragments=1, status="completed")

    set_ingest_runner(runner)
    try:
        async with build_worker(temporal_env.client, temporal_settings_fixture):
            request = ingest_request(
                temporal_settings_fixture, folder="input", batch_id="same"
            )
            first = await temporal_env.client.start_workflow(
                IngestWorkflow.run,
                request,
                id=workflow_id_for("same"),
                task_queue=temporal_settings_fixture.task_queue,
                id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
            second = await temporal_env.client.start_workflow(
                IngestWorkflow.run,
                request,
                id=workflow_id_for("same"),
                task_queue=temporal_settings_fixture.task_queue,
                id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
            assert first.id == second.id
            assert first.run_id == second.run_id
            await first.result()
        assert calls == ["same"]
    finally:
        set_ingest_runner(None)


async def test_reject_duplicate_after_success(
    temporal_env: WorkflowEnvironment,
    temporal_settings_fixture: TemporalSettings,
) -> None:
    """After a closed successful run, a second start is rejected (`REJECT_DUPLICATE`)."""

    async def runner(settings: TemporalSettings, folder: str, batch_id: str) -> IngestOutcome:
        return IngestOutcome(documents=1, fragments=1, status="completed")

    set_ingest_runner(runner)
    try:
        async with build_worker(temporal_env.client, temporal_settings_fixture):
            request = ingest_request(
                temporal_settings_fixture, folder="input", batch_id="done"
            )
            handle = await temporal_env.client.start_workflow(
                IngestWorkflow.run,
                request,
                id=workflow_id_for("done"),
                task_queue=temporal_settings_fixture.task_queue,
                id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
            await handle.result()
            with pytest.raises(WorkflowAlreadyStartedError):
                await temporal_env.client.start_workflow(
                    IngestWorkflow.run,
                    request,
                    id=workflow_id_for("done"),
                    task_queue=temporal_settings_fixture.task_queue,
                    id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
                    id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                )
    finally:
        set_ingest_runner(None)


async def test_activity_retries_then_succeeds(
    temporal_env: WorkflowEnvironment,
    temporal_settings_fixture: TemporalSettings,
) -> None:
    """Finite retries: the Activity fails once, then passes (the attempt cap from the request)."""
    attempts: list[int] = []

    async def runner(settings: TemporalSettings, folder: str, batch_id: str) -> IngestOutcome:
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("transient")
        return IngestOutcome(documents=1, fragments=1, status="completed")

    set_ingest_runner(runner)
    try:
        settings = temporal_settings_fixture
        async with Worker(
            temporal_env.client,
            task_queue=settings.task_queue,
            workflows=[IngestWorkflow],
            activities=[ingest_activity],
            max_concurrent_activities=1,
        ):
            request = IngestRequest(
                folder="input",
                batch_id="retry",
                policy=ingest_request(settings, folder="input", batch_id="retry").policy,
            )
            handle = await temporal_env.client.start_workflow(
                IngestWorkflow.run,
                request,
                id=workflow_id_for("retry"),
                task_queue=settings.task_queue,
            )
            summary = await handle.result()
        assert len(attempts) == 2
        assert summary.status == "completed"
    finally:
        set_ingest_runner(None)


# --- TopicReportWorkflow ---


class _ReportRunners:
    """Light analysis runners and a fake ES client: the Workflow without LLM/ES."""

    def __init__(self, settings: TemporalSettings) -> None:
        self.es = FakeReportES()
        self.settings = settings
        self.covered = 0
        self.total = 0
        self.status = "completed"

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Replace the Activity settings, the scope freeze, the analysis, and the publication client."""
        monkeypatch.setattr(activities, "temporal_settings", lambda: self.settings)

        async def freeze_runner(settings: TemporalSettings) -> ReportScope:
            del settings
            return ReportScope(
                document_ids=("doc-a", "doc-b"), corpus_hash=corpus_hash_for(["doc-a", "doc-b"])
            )

        async def analyze_runner(
            settings: TemporalSettings, period: str, scope: ReportScope
        ) -> AnalysisOutcome:
            del settings, scope
            return AnalysisOutcome(
                report_markdown=f"# Corpus topics ({period})\n\nbody",
                title=f"Corpus topics ({period})",
                documents_covered=self.covered,
                documents_total=self.total,
                status=self.status,  # type: ignore[arg-type]
            )

        set_freeze_runner(freeze_runner)
        set_analyze_runner(analyze_runner)
        set_report_index_client(self.es)

    def uninstall(self) -> None:
        """Restore the default runners (after the test)."""
        set_freeze_runner(None)
        set_analyze_runner(None)
        set_report_index_client(None)


async def test_report_workflow_publishes_report(
    temporal_env: WorkflowEnvironment,
    temporal_settings_fixture: TemporalSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`TopicReportWorkflow`: freeze → analyze → publish; file + index + registry."""
    runners = _ReportRunners(temporal_settings_fixture)
    runners.covered = 2
    runners.total = 2
    runners.install(monkeypatch)
    try:
        async with build_worker(
            temporal_env.client, temporal_settings_fixture, max_concurrent_activities=1
        ):
            request = report_request(
                temporal_settings_fixture, period="2026-12-13T02:00"
            )
            handle = await temporal_env.client.start_workflow(
                TopicReportWorkflow.run,
                request,
                id=report_workflow_id_for("2026-12-13T02:00"),
                task_queue=temporal_settings_fixture.task_queue,
            )
            ref = await handle.result()
        assert ref.period == "2026-12-13T02:00"
        assert ref.status == "completed"
        assert ref.documents_covered == 2
        assert ref.path == "_reports/topics_2026-12-13T02:00.md"
        assert len(runners.es.docs) == 1
        index = load_index(temporal_settings_fixture)
        assert index["latest"] == ref.report_id
        # The report:<period> durable key is set after publication.
        store = activities.open_state_store(temporal_settings_fixture)
        try:
            from anlp_temporal.detect import STATE_TASK_ID

            assert store.has_operation(STATE_TASK_ID, f"report:2026-12-13T02:00")
        finally:
            store.close()
    finally:
        runners.uninstall()


async def test_report_workflow_failure_is_partial_without_duplicate(
    temporal_env: WorkflowEnvironment,
    temporal_settings_fixture: TemporalSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`LAB04_FAIL_ANALYZE_ONCE`: the analysis fails once → retry → partial, no duplicate report."""
    runners = _ReportRunners(temporal_settings_fixture)
    runners.covered = 1
    runners.total = 2
    runners.status = "partial"
    runners.install(monkeypatch)
    period = f"2026-12-13T03:00-{uuid4().hex[:8]}"  # a unique period (a clean durable key)

    settings = temporal_settings_fixture
    fail_settings = settings.model_copy(update={"fail_analyze_once": True})
    monkeypatch.setattr(activities, "temporal_settings", lambda: fail_settings)
    try:
        async with build_worker(
            temporal_env.client, settings, max_concurrent_activities=1
        ):
            request = report_request(settings, period=period)
            handle = await temporal_env.client.start_workflow(
                TopicReportWorkflow.run,
                request,
                id=report_workflow_id_for(period),
                task_queue=settings.task_queue,
            )
            ref = await handle.result()
        assert ref.status == "partial"
        # Exactly one report, despite one analysis retry.
        assert len(runners.es.docs) == 1
        index = load_index(settings)
        assert len(index["reports"]) == 1
    finally:
        runners.uninstall()


async def test_report_workflow_uses_deterministic_fallback_period(
    temporal_env: WorkflowEnvironment,
    temporal_settings_fixture: TemporalSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty period → the deterministic `workflow.now()` fallback (not `datetime.now()`)."""
    runners = _ReportRunners(temporal_settings_fixture)
    runners.covered = 0
    runners.total = 0
    runners.install(monkeypatch)
    try:
        async with build_worker(
            temporal_env.client, temporal_settings_fixture, max_concurrent_activities=1
        ):
            request = report_request(temporal_settings_fixture, period="")
            handle = await temporal_env.client.start_workflow(
                TopicReportWorkflow.run,
                request,
                id="report-fallback",
                task_queue=temporal_settings_fixture.task_queue,
            )
            ref = await handle.result()
        assert ref.period  # the period was formed deterministically inside the Workflow
        assert ref.period.startswith("20")  # YYYY-...
    finally:
        runners.uninstall()
