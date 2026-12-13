"""The Temporal Schedule: create, list, trigger, pause, and delete.

The schedule lifecycle is checked against a real local dev-server
(`WorkflowEnvironment.start_local`): `create_schedule(id, Schedule(...))` positionally, the
interval and `overlap=SKIP`, `list_schedules`, `trigger_schedule` (a real Workflow run), and
`pause_schedule`/`stop_schedule`. Topic analysis is replaced with light runners
(`set_freeze_runner`/`set_analyze_runner`) and a fake publication ES client, so no LLM/ES is
needed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta

import pytest
from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleSpec,
)
from temporalio.testing import WorkflowEnvironment

import anlp_temporal.activities as activities
from anlp_temporal.activities import (
    AnalysisOutcome,
    set_analyze_runner,
    set_freeze_runner,
    set_report_index_client,
)
from anlp_temporal.config import TemporalSettings
from anlp_temporal.contracts import ReportScope
from anlp_temporal.reports import corpus_hash_for, load_index
from anlp_temporal.schedules import (
    build_schedule,
    create_schedule,
    list_schedules,
    pause_schedule,
    stop_schedule,
    trigger_schedule,
)
from anlp_temporal.worker import build_worker

from .test_reports import FakeReportES


class _FastRunners:
    """Light analysis runners and a fake ES client: no LLM/ES (deterministic)."""

    def __init__(self, settings: TemporalSettings) -> None:
        self.es = FakeReportES()
        self.settings = settings

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Replace the Activity settings, the scope freeze, the analysis, and the publication client."""
        monkeypatch.setattr(activities, "temporal_settings", lambda: self.settings)

        async def freeze_runner(settings: TemporalSettings) -> ReportScope:
            del settings
            return ReportScope(document_ids=(), corpus_hash=corpus_hash_for([]))

        async def analyze_runner(
            settings: TemporalSettings, period: str, scope: ReportScope
        ) -> AnalysisOutcome:
            del settings, scope
            return AnalysisOutcome(
                report_markdown=f"# Corpus topics ({period})\n\nbody",
                title=f"Corpus topics ({period})",
                documents_covered=0,
                documents_total=0,
                status="completed",
            )

        set_freeze_runner(freeze_runner)
        set_analyze_runner(analyze_runner)
        set_report_index_client(self.es)

    def uninstall(self) -> None:
        """Restore the default runners (after the test)."""
        set_freeze_runner(None)
        set_analyze_runner(None)
        set_report_index_client(None)


async def _wait_for_workflows(client: Client, schedule_id: str, *, expected: int) -> list[str]:
    """Wait for at least `expected` schedule Workflows to appear (polling)."""
    for _ in range(60):
        ids = [
            wf.id
            async for wf in client.list_workflows(
                query=f'WorkflowId STARTS_WITH "{schedule_id}-"'
            )
        ]
        if len(ids) >= expected:
            return ids
        await asyncio.sleep(0.2)
    return []


async def _wait_for_pause(client: Client, schedule_id: str) -> dict[str, object]:
    """Wait until `list_schedules` reflects the pause (visibility is eventually consistent)."""
    item: dict[str, object] = {}
    for _ in range(60):
        schedules = await list_schedules(client)
        found = next((entry for entry in schedules if entry["id"] == schedule_id), None)
        if found is not None:
            item = found
            if found["paused"] is True:
                return item
        await asyncio.sleep(0.2)
    return item


def test_build_schedule_uses_interval_and_skip(temporal_settings_fixture: TemporalSettings) -> None:
    """`build_schedule`: the interval from the argument, overlap=SKIP, and an action with task_queue."""
    schedule: Schedule = build_schedule(temporal_settings_fixture, interval_seconds=120.0)
    assert isinstance(schedule.spec, ScheduleSpec)
    assert schedule.spec.intervals[0].every == timedelta(seconds=120)
    assert isinstance(schedule.policy, SchedulePolicy)
    assert schedule.policy.overlap == ScheduleOverlapPolicy.SKIP
    action = schedule.action
    assert isinstance(action, ScheduleActionStartWorkflow)
    assert action.task_queue == temporal_settings_fixture.task_queue
    assert action.id.startswith(temporal_settings_fixture.schedule_id)


def test_build_schedule_default_interval(temporal_settings_fixture: TemporalSettings) -> None:
    """Without an explicit interval, `TEMPORAL_REPORT_INTERVAL_SECONDS` is used."""
    schedule = build_schedule(temporal_settings_fixture)
    assert schedule.spec.intervals[0].every == timedelta(
        seconds=temporal_settings_fixture.report_interval_seconds
    )


async def test_schedule_lifecycle(
    temporal_env: WorkflowEnvironment,
    make_temporal_settings: Callable[..., TemporalSettings],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Create → list → trigger → pause → delete (a real dev-server)."""
    target = temporal_env.client.service_client.config.target_host
    settings = make_temporal_settings(
        TEMPORAL_ADDRESS=target, TEMPORAL_TASK_QUEUE="q-sched"
    )
    client = temporal_env.client
    runners = _FastRunners(settings)
    runners.install(monkeypatch)
    try:
        handle = await create_schedule(client, settings, interval_seconds=3600.0)
        assert handle.id == settings.schedule_id

        schedules = await list_schedules(client)
        listed = next(item for item in schedules if item["id"] == settings.schedule_id)
        assert listed["interval_seconds"] == [3600.0]
        assert listed["paused"] is False

        async with build_worker(client, settings, max_concurrent_activities=1):
            await trigger_schedule(client, settings)
            workflow_ids = await _wait_for_workflows(client, settings.schedule_id, expected=1)
        assert workflow_ids
        assert workflow_ids[0].startswith(f"{settings.schedule_id}-")

        await pause_schedule(client, settings, note="test pause")
        paused = await _wait_for_pause(client, settings.schedule_id)
        assert paused["paused"] is True
        assert paused["note"] == "test pause"

        await stop_schedule(client, settings)
        remaining = [item["id"] for item in await list_schedules(client)]
        assert settings.schedule_id not in remaining
    finally:
        runners.uninstall()


async def test_trigger_runs_report_workflow_once(
    temporal_env: WorkflowEnvironment,
    make_temporal_settings: Callable[..., TemporalSettings],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`trigger_schedule` starts `TopicReportWorkflow`; exactly one report is published."""
    target = temporal_env.client.service_client.config.target_host
    settings = make_temporal_settings(
        TEMPORAL_ADDRESS=target, TEMPORAL_TASK_QUEUE="q-sched-run"
    )
    client = temporal_env.client
    runners = _FastRunners(settings)
    runners.install(monkeypatch)
    try:
        await create_schedule(client, settings, interval_seconds=3600.0)
        async with build_worker(client, settings, max_concurrent_activities=1):
            await trigger_schedule(client, settings)
            await _wait_for_workflows(client, settings.schedule_id, expected=1)
        index = load_index(settings)
        assert len(index["reports"]) == 1
        assert len(runners.es.docs) == 1
        await stop_schedule(client, settings)
    finally:
        runners.uninstall()
