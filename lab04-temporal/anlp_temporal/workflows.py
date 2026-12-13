"""Lab 04 Workflows: auto-ingest (`IngestWorkflow`) and topic reports (`TopicReportWorkflow`).

A Workflow **only coordinates**: it never writes to disk, calls the LLM/ES, or imports
`anlp_*` (otherwise the Temporal sandbox breaks determinism). All I/O lives in
`activities.py`; only the small pydantic contracts from `contracts.py` cross the Temporal
history.

The Activity policy (retries/timeouts/heartbeat) arrives inside the request — the Workflow is
deterministic and reads no environment. Calls use **string names**
(`INGEST_ACTIVITY_NAME`/`FREEZE_SCOPE_ACTIVITY_NAME`/`ANALYZE_ACTIVITY_NAME`/
`PUBLISH_REPORT_ACTIVITY_NAME`) so that `activities.py` never enters the sandbox.

Deduplication happens at the client level (`client.py`): `USE_EXISTING` (running) plus
`REJECT_DUPLICATE` (a closed successful run); reprocessing a closed failed run happens
through the detector rescan (the Activity sets the durable key after success).
`TopicReportWorkflow` additionally never computes the period via `datetime.now()`: the period
arrives as an input argument (Schedule/CLI), otherwise the deterministic `workflow.now()` is
used.
"""

from __future__ import annotations

from datetime import timedelta
from typing import cast

from beartype import beartype
from temporalio import workflow
from temporalio.common import RetryPolicy

from anlp_temporal.contracts import (
    ANALYZE_ACTIVITY_NAME,
    FREEZE_SCOPE_ACTIVITY_NAME,
    INGEST_ACTIVITY_NAME,
    PUBLISH_REPORT_ACTIVITY_NAME,
    ActivityPolicy,
    AnalyzeRequest,
    IngestRequest,
    IngestSummary,
    ReportDraft,
    ReportRef,
    ReportRequest,
    ReportScope,
)


@workflow.defn
class IngestWorkflow:
    """Auto-ingest of one batch: call `ingest_activity` with finite retries."""

    @workflow.run
    @beartype
    async def run(self, request: IngestRequest) -> IngestSummary:
        """Run the ingest Activity and return the summary.

        `start_to_close_timeout`/`heartbeat_timeout`/`retry_policy` come from the request
        policy: without `heartbeat_timeout`, killing the Worker would wait for the full
        `start_to_close_timeout` and a restart would take unreproducibly long to show up.
        """
        policy = request.policy
        summary = await workflow.execute_activity(
            INGEST_ACTIVITY_NAME,
            request,
            result_type=IngestSummary,
            start_to_close_timeout=timedelta(seconds=policy.start_to_close_seconds),
            heartbeat_timeout=timedelta(seconds=policy.heartbeat_seconds),
            retry_policy=RetryPolicy(maximum_attempts=policy.maximum_attempts),
        )
        return cast(IngestSummary, summary)


@beartype
def _start_to_close(policy: ActivityPolicy) -> timedelta:
    """The single-run Activity timeout from the request policy."""
    return timedelta(seconds=policy.start_to_close_seconds)


@beartype
def _heartbeat_timeout(policy: ActivityPolicy) -> timedelta:
    """The Activity heartbeat timeout from the request policy."""
    return timedelta(seconds=policy.heartbeat_seconds)


@beartype
def _retry_policy(policy: ActivityPolicy) -> RetryPolicy:
    """The finite Activity retry policy from the request policy."""
    return RetryPolicy(maximum_attempts=policy.maximum_attempts)


@workflow.defn
class TopicReportWorkflow:
    """Topic report: scope freeze → analysis → publication.

    `period` arrives as an input argument (Schedule/CLI). When empty, the Workflow uses the
    deterministic `workflow.now()` fallback — **not** `datetime.now()`, which would give a
    retry a different period and a second report. The chain of three Activities is
    `freeze_scope_activity` → `analyze_activity` → `publish_report_activity`; only IDs and
    light references pass between steps (the report draft lives in a file).
    """

    @workflow.run
    @beartype
    async def run(self, request: ReportRequest) -> ReportRef:
        """Freeze the scope, analyze topics, and publish the report."""
        period = request.period or workflow.now().strftime("%Y-%m-%dT%H:%M")
        policy = request.policy
        scope = await workflow.execute_activity(
            FREEZE_SCOPE_ACTIVITY_NAME,
            period,
            result_type=ReportScope,
            start_to_close_timeout=_start_to_close(policy),
            heartbeat_timeout=_heartbeat_timeout(policy),
            retry_policy=_retry_policy(policy),
        )
        draft = await workflow.execute_activity(
            ANALYZE_ACTIVITY_NAME,
            AnalyzeRequest(period=period, scope=scope, policy=policy),
            result_type=ReportDraft,
            start_to_close_timeout=_start_to_close(policy),
            heartbeat_timeout=_heartbeat_timeout(policy),
            retry_policy=_retry_policy(policy),
        )
        ref = await workflow.execute_activity(
            PUBLISH_REPORT_ACTIVITY_NAME,
            args=[ReportRequest(period=period, policy=policy), draft],
            result_type=ReportRef,
            start_to_close_timeout=_start_to_close(policy),
            heartbeat_timeout=_heartbeat_timeout(policy),
            retry_policy=_retry_policy(policy),
        )
        return cast(ReportRef, ref)


__all__ = ["IngestWorkflow", "TopicReportWorkflow"]
