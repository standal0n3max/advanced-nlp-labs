"""A Temporal Schedule for periodic reports.

The Schedule starts `TopicReportWorkflow` every `TEMPORAL_REPORT_INTERVAL_SECONDS` and is
managed from the CLI (`schedule-create`/`schedule-list`/`schedule-trigger`/
`schedule-pause`/`schedule-stop`):

- **create** — `client.create_schedule(TEMPORAL_SCHEDULE_ID, Schedule(...))`
  **positionally** (`id` first, not `id=`): the interval is `ScheduleSpec(
  intervals=[ScheduleIntervalSpec(every=...)])`, the overlap policy is
  `SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP)` (a long analysis and a short interval
  never pile up runs);
- **pause** — `ScheduleHandle.pause(note=...)` (stops runs while keeping the schedule and
  history);
- **stop** — `ScheduleHandle.delete()` (removes the schedule);
- **trigger** — `ScheduleHandle.trigger()` (an immediate run for demos).

The report period is formed on fire: the Workflow argument is empty, so the period comes from
the deterministic `workflow.now()` inside the Workflow (not `datetime.now()`). A repeat run
for the same period is safe: `analyze_activity`/`publish_report_activity` are idempotent by
`report_id = sha1(period)` and the durable key `report:<period>`, while Temporal appends the
fire timestamp to `ScheduleActionStartWorkflow(id=...)`, giving each run a unique Workflow ID
(otherwise a repeat trigger would hit an occupied ID).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, cast

from beartype import beartype
from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleHandle,
    ScheduleIntervalSpec,
    ScheduleListDescription,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleSpec,
)
from temporalio.common import RetryPolicy

from anlp_temporal.config import TemporalSettings, temporal_settings
from anlp_temporal.contracts import ActivityPolicy, ReportRequest
from anlp_temporal.workflows import TopicReportWorkflow

# The default finite number of report Activity attempts in the schedule.
DEFAULT_SCHEDULE_ATTEMPTS = 3


@beartype
def build_schedule(
    settings: TemporalSettings,
    *,
    interval_seconds: float | None = None,
    policy_attempts: int = DEFAULT_SCHEDULE_ATTEMPTS,
) -> Schedule:
    """Build the `Schedule` for `TopicReportWorkflow`: an interval plus overlap=SKIP.

    The Workflow argument is a `ReportRequest` with an empty period: the real period comes
    from `workflow.now()` when the Workflow fires (deterministically). The Activity retry
    policy matches the rest of the lab. `id` is a prefix that Temporal extends with the fire
    timestamp, so every run is unique and a repeat `trigger` never conflicts on the Workflow
    ID.
    """
    every = interval_seconds if interval_seconds is not None else settings.report_interval_seconds
    policy = ActivityPolicy(
        maximum_attempts=policy_attempts,
        heartbeat_seconds=settings.heartbeat_seconds,
    )
    action = ScheduleActionStartWorkflow(
        TopicReportWorkflow.run,
        ReportRequest(period="", policy=policy),
        id=f"{settings.schedule_id}-run",
        task_queue=settings.task_queue,
        retry_policy=RetryPolicy(maximum_attempts=policy_attempts),
    )
    spec = ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(seconds=every))])
    overlap = SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP)
    return Schedule(action=action, spec=spec, policy=overlap)


@beartype
async def create_schedule(
    client: Client,
    settings: TemporalSettings | None = None,
    *,
    interval_seconds: float | None = None,
) -> ScheduleHandle:
    """Create the report schedule (id from settings). `id` is passed **positionally**."""
    cfg = settings if settings is not None else temporal_settings()
    schedule = build_schedule(cfg, interval_seconds=interval_seconds)
    return await client.create_schedule(cfg.schedule_id, schedule)


@beartype
async def list_schedules(client: Client) -> list[dict[str, Any]]:
    """List schedules: id, interval, and paused flag (for the `schedule-list` CLI command).

    The `Client.list_schedules` annotation in the SDK is inaccurate (marked as returning
    `ScheduleAsyncIterator` although it is an `async def`), so we cast to `Any` and iterate.
    The `schedule` in the description can be `None` (raw form), so we check.
    """
    result: list[dict[str, Any]] = []
    iterator = await cast("Any", client.list_schedules())
    async for description in iterator:
        item: ScheduleListDescription = description
        listed = item.schedule
        intervals = (
            [interval.every.total_seconds() for interval in listed.spec.intervals]
            if listed is not None
            else []
        )
        result.append(
            {
                "id": item.id,
                "paused": listed.state.paused if listed is not None else False,
                "note": listed.state.note if listed is not None else None,
                "interval_seconds": intervals,
            }
        )
    return result


@beartype
def schedule_handle(client: Client, settings: TemporalSettings | None = None) -> ScheduleHandle:
    """The schedule handle by id from settings (no server call)."""
    cfg = settings if settings is not None else temporal_settings()
    return client.get_schedule_handle(cfg.schedule_id)


@beartype
async def trigger_schedule(
    client: Client, settings: TemporalSettings | None = None
) -> None:
    """Immediately start one schedule run (demo/test)."""
    await schedule_handle(client, settings).trigger()


@beartype
async def pause_schedule(
    client: Client, settings: TemporalSettings | None = None, *, note: str = "paused by CLI"
) -> None:
    """Pause the schedule (runs stop, the schedule is preserved)."""
    await schedule_handle(client, settings).pause(note=note)


@beartype
async def stop_schedule(client: Client, settings: TemporalSettings | None = None) -> None:
    """Delete the schedule."""
    await schedule_handle(client, settings).delete()


__all__ = [
    "DEFAULT_SCHEDULE_ATTEMPTS",
    "build_schedule",
    "create_schedule",
    "list_schedules",
    "pause_schedule",
    "schedule_handle",
    "stop_schedule",
    "trigger_schedule",
]
