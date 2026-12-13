"""Temporal client: connection, `IngestWorkflow` start, and `TopicReportWorkflow` start.

Two-level idempotency for ingest:

1. **Temporal ID** (this module): the Workflow ID is `ingest-<batch_id>`, with
   `id_conflict_policy=USE_EXISTING` (a repeat signal while *running* reuses the same run)
   plus `id_reuse_policy=REJECT_DUPLICATE` (after a *closed successful* run a new start is
   rejected — no second document). `USE_EXISTING` does **not** cover a closed *failed* run —
   the detector rescan replays that through the durable key.
2. **The durable key in the Activity** (`activities.py`): `ingest:<batch_id>` is set after a
   successful L0/L1/L2 write and status update.

`start_report` starts `TopicReportWorkflow` for a period; report deduplication uses the
durable key `report:<period>` in the `publish_report_activity` Activity (plus `report_id` =
sha1(period) as the ES entry `_id`), so a repeat run creates no second report.

The client is created with `pydantic_data_converter` so contracts travel as pydantic models
(the payload boundary carries only IDs and small counters).
"""

from __future__ import annotations

from datetime import UTC, datetime

from beartype import beartype
from temporalio.client import Client, WorkflowHandle
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.contrib.pydantic import pydantic_data_converter

from anlp_temporal.config import TemporalSettings, temporal_settings
from anlp_temporal.contracts import (
    ActivityPolicy,
    IngestRequest,
    IngestSummary,
    ReportRef,
    ReportRequest,
)
from anlp_temporal.workflows import IngestWorkflow, TopicReportWorkflow

# The single-run timeout of the ingest Activity (including retries). Corpus ingestion is a
# long operation (embeddings plus ES writes), so the window is wide.
INGEST_START_TO_CLOSE_SECONDS = 900.0

# The single-run timeout of the topic-analysis Activity (an L1/L2 walk of the whole scope plus LLM).
ANALYZE_START_TO_CLOSE_SECONDS = 1800.0


@beartype
async def connect_temporal(settings: TemporalSettings | None = None) -> Client:
    """Connect to the Temporal Service (dev-server by default) with the pydantic converter."""
    cfg = settings if settings is not None else temporal_settings()
    return await Client.connect(
        cfg.address,
        namespace=cfg.namespace,
        data_converter=pydantic_data_converter,
    )


@beartype
def workflow_id_for(batch_id: str) -> str:
    """The deterministic Workflow ID of a batch (the basis of primary deduplication)."""
    return f"ingest-{batch_id}"


@beartype
def ingest_request(settings: TemporalSettings, *, folder: str, batch_id: str) -> IngestRequest:
    """Build an `IngestRequest` with the Activity policy from the lab settings."""
    return IngestRequest(
        folder=folder,
        batch_id=batch_id,
        policy=ActivityPolicy(
            maximum_attempts=settings.activity_max_attempts,
            heartbeat_seconds=settings.heartbeat_seconds,
            start_to_close_seconds=INGEST_START_TO_CLOSE_SECONDS,
        ),
    )


@beartype
async def start_ingest(
    client: Client,
    settings: TemporalSettings,
    *,
    folder: str,
    batch_id: str,
) -> WorkflowHandle[IngestWorkflow, IngestSummary]:
    """Start `IngestWorkflow` with deduplication by Temporal ID.

    A repeat call while the run is *running* returns the existing one (no duplicate
    execution); after a closed successful run it raises `WorkflowAlreadyStartedError`.
    """
    request = ingest_request(settings, folder=folder, batch_id=batch_id)
    return await client.start_workflow(
        IngestWorkflow.run,
        request,
        id=workflow_id_for(batch_id),
        task_queue=settings.task_queue,
        id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
    )


@beartype
def report_workflow_id_for(period: str) -> str:
    """The deterministic Workflow ID of a period's report (`report-<period>`)."""
    return f"report-{period}"


@beartype
def current_period(moment: datetime | None = None) -> str:
    """The report period `YYYY-MM-DDTHH:MM` (UTC) — a string for the CLI/Schedule.

    The period is formed **outside** the Workflow (client/CLI) and arrives as an input
    argument: `datetime.now()` is forbidden inside the Workflow (otherwise a retry would
    yield a different period and a second report).
    """
    now = moment if moment is not None else datetime.now(UTC)
    return now.strftime("%Y-%m-%dT%H:%M")


@beartype
def report_request(
    settings: TemporalSettings, *, period: str, start_to_close_seconds: float | None = None
) -> ReportRequest:
    """Build a `ReportRequest` with the Activity policy from the lab settings."""
    window = (
        start_to_close_seconds
        if start_to_close_seconds is not None
        else ANALYZE_START_TO_CLOSE_SECONDS
    )
    return ReportRequest(
        period=period,
        policy=ActivityPolicy(
            maximum_attempts=settings.activity_max_attempts,
            heartbeat_seconds=settings.heartbeat_seconds,
            start_to_close_seconds=window,
        ),
    )


@beartype
async def start_report(
    client: Client,
    settings: TemporalSettings,
    *,
    period: str,
) -> WorkflowHandle[TopicReportWorkflow, ReportRef]:
    """Start `TopicReportWorkflow` for a period with deduplication by Temporal ID.

    A repeat call while the run is *running* returns the existing one; after a closed
    successful run it raises `WorkflowAlreadyStartedError` (no second report). In addition,
    the publication Activity sets the durable key `report:<period>`.
    """
    request = report_request(settings, period=period)
    return await client.start_workflow(
        TopicReportWorkflow.run,
        request,
        id=report_workflow_id_for(period),
        task_queue=settings.task_queue,
        id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
    )


__all__ = [
    "ANALYZE_START_TO_CLOSE_SECONDS",
    "INGEST_START_TO_CLOSE_SECONDS",
    "connect_temporal",
    "current_period",
    "ingest_request",
    "report_request",
    "report_workflow_id_for",
    "start_ingest",
    "start_report",
    "workflow_id_for",
]
