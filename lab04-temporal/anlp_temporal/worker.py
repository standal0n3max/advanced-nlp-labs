"""The Temporal Worker: Workflows, Activities, and the Activity executor.

The Worker serves one task queue (`TEMPORAL_TASK_QUEUE`) and registers:

- the `IngestWorkflow` and `TopicReportWorkflow` Workflows — coordination, sandbox-safe;
- the `ingest_activity`, `freeze_scope_activity`, `analyze_activity`, and
  `publish_report_activity` Activities (all I/O).

Activities mix synchronous and asynchronous code: Lab 03 ingestion/analysis is `async` but
runs synchronous ES/FS calls inside, so we set an `activity_executor` (`ThreadPoolExecutor`).
We cap `max_concurrent_activities` at 1-2: the shared checkpointer/`StateStore` is SQLite and
concurrent Activities hit a lock (a Lab 02/03 pitfall). The executor's `max_workers` is at
least `max_concurrent_activities`, otherwise the SDK warns that threads are insufficient for
multithreaded Activities.

To run: `run_worker` connects (`client.connect_temporal`) and spins `worker.run()` until
cancelled. The retry/timeout/heartbeat policy lives in the request contract (see
`client.py`/`schedules.py`), not here.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from beartype import beartype
from temporalio.client import Client
from temporalio.worker import Worker

from anlp_temporal.activities import (
    analyze_activity,
    freeze_scope_activity,
    ingest_activity,
    publish_report_activity,
)
from anlp_temporal.client import connect_temporal
from anlp_temporal.config import TemporalSettings, temporal_settings
from anlp_temporal.workflows import IngestWorkflow, TopicReportWorkflow

# The cap on concurrent Activities: the shared SQLite (checkpointer/StateStore).
DEFAULT_MAX_CONCURRENT_ACTIVITIES = 2


@beartype
def build_worker(
    client: Client,
    settings: TemporalSettings | None = None,
    *,
    max_concurrent_activities: int = DEFAULT_MAX_CONCURRENT_ACTIVITIES,
) -> Worker:
    """Build the Worker for the lab task queue (Workflows + Activities + executor).

    The executor's `max_workers` is at least `max_concurrent_activities`; otherwise the SDK
    warns that synchronous Activities will run out of threads.
    """
    cfg = settings if settings is not None else temporal_settings()
    executor = ThreadPoolExecutor(
        max_workers=max(max_concurrent_activities, DEFAULT_MAX_CONCURRENT_ACTIVITIES),
        thread_name_prefix="anlp-temporal",
    )
    return Worker(
        client,
        task_queue=cfg.task_queue,
        workflows=[IngestWorkflow, TopicReportWorkflow],
        activities=[
            ingest_activity,
            freeze_scope_activity,
            analyze_activity,
            publish_report_activity,
        ],
        activity_executor=executor,
        max_concurrent_activities=max_concurrent_activities,
    )


@beartype
async def run_worker(
    settings: TemporalSettings | None = None,
    *,
    max_concurrent_activities: int = DEFAULT_MAX_CONCURRENT_ACTIVITIES,
) -> None:
    """Connect to Temporal and run the Worker until cancelled (Ctrl+C)."""
    cfg = settings if settings is not None else temporal_settings()
    client = await connect_temporal(cfg)
    worker = build_worker(client, cfg, max_concurrent_activities=max_concurrent_activities)
    await worker.run()


__all__ = ["DEFAULT_MAX_CONCURRENT_ACTIVITIES", "build_worker", "run_worker"]
