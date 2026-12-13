"""Lab 04 Pydantic contracts for Workflow input/output.

This module is **sandbox-safe**: it imports only `pydantic`, without `langchain`,
`elasticsearch`, or `anlp_*`. Both `workflows.py` (inside the Temporal sandbox) and
`activities.py` (where all I/O lives) read it. The Temporal history boundary holds: only
IDs and small metadata cross the Workflow, while large texts and reports live in files and
artifacts.

Serialization: Temporal can turn Pydantic models into JSON via
`temporalio.contrib.pydantic.pydantic_data_converter` (wired on the client/worker). Here
only the models matter — they carry no large fields.
"""

from __future__ import annotations

from typing import Literal

from beartype import beartype
from pydantic import BaseModel, ConfigDict, Field

# The report Workflow's completion status (partial on a limit/error).
ReportStatus = Literal["completed", "partial"]

# The ingest Workflow's completion status.
IngestStatus = Literal["completed", "partial", "failed"]

# The ingest Activity name: the Workflow calls it by string name so that it does not
# import `activities.py` (langchain/ES/anlp_*) into the sandbox.
INGEST_ACTIVITY_NAME = "ingest_activity"

# The report Activity names: scope freeze, topic analysis, report publication.
FREEZE_SCOPE_ACTIVITY_NAME = "freeze_scope"
ANALYZE_ACTIVITY_NAME = "analyze_activity"
PUBLISH_REPORT_ACTIVITY_NAME = "publish_report"


class ActivityPolicy(BaseModel):
    """The Activity policy (retries/timeouts/heartbeat) carried in the workflow request.

    A Workflow is **sandbox-safe** and does not read `.env`/settings, so the policy numbers
    arrive from `TemporalSettings` through `IngestRequest` (client/CLI). Only three small
    numbers cross the Temporal history — the payload boundary holds.
    """

    model_config = ConfigDict(frozen=True)

    maximum_attempts: int = Field(default=3, ge=1, description="Finite number of Activity attempts")
    heartbeat_seconds: float = Field(default=30.0, gt=0, description="Activity heartbeat timeout")
    start_to_close_seconds: float = Field(
        default=900.0, gt=0, description="Timeout of one Activity run (including retries)"
    )


class IngestRequest(BaseModel):
    """The `IngestWorkflow` input: the new-files folder, the batch id, and the Activity policy.

    `batch_id` is the hash of the file set (the detector's output); it goes into the Temporal
    Workflow ID (`ingest-<batch_id>`) and the durable key (`ingest:<batch_id>`). `policy`
    sets the finite Activity retries/timeouts/heartbeat.
    """

    model_config = ConfigDict(frozen=True)

    folder: str = Field(description="The new-files folder inside workspace (e.g. workspace/input)")
    batch_id: str = Field(description="The deterministic hash of the batch's file set")
    policy: ActivityPolicy = Field(
        default_factory=ActivityPolicy, description="Activity policy (retries/timeouts/heartbeat)"
    )


class IngestSummary(BaseModel):
    """The `IngestWorkflow` output: how many documents/fragments were written and the status."""

    model_config = ConfigDict(frozen=True)

    documents: int = Field(ge=0, description="Number of indexed L0 documents")
    fragments: int = Field(ge=0, description="Number of written L2 fragments")
    batch_id: str = Field(description="The batch id the Workflow worked on")
    status: IngestStatus = Field(default="completed", description="Completion status")


class ReportRef(BaseModel):
    """The `TopicReportWorkflow` output: a reference to the published report (no text).

    The markdown report itself lives in the file at `path`; only the reference and coverage
    counters cross the Temporal history (payload boundary).
    """

    model_config = ConfigDict(frozen=True)

    report_id: str = Field(description="Stable report id = sha1(period)")
    path: str = Field(description="The report file path, e.g. _reports/topics_<period>.md")
    period: str = Field(description="The report period (a string formed by the Schedule/CLI)")
    documents_covered: int = Field(ge=0, description="How many documents entered the analysis")
    documents_total: int = Field(ge=0, description="How many documents were in the scope")
    status: ReportStatus = Field(default="completed", description="completed | partial")


class ReportScope(BaseModel):
    """The frozen analysis scope: the `document_id` list from L0 and its hash.

    It is frozen **at the start** of the run so that a retry/re-run analyzes the same
    document set (the corpus may have grown between attempts). `corpus_hash` is the hash of
    the sorted ID list and goes into `anlp_l0_reports`/`index.json`.
    """

    model_config = ConfigDict(frozen=True)

    document_ids: tuple[str, ...] = Field(description="Sorted document_id values from L0")
    corpus_hash: str = Field(description="sha1 of the sorted document_id list")


class AnalyzeRequest(BaseModel):
    """The `analyze_activity` input: the period, the frozen scope, and the Activity policy."""

    model_config = ConfigDict(frozen=True)

    period: str = Field(description="The report period (a string)")
    scope: ReportScope = Field(description="The frozen analysis scope (document_id from L0)")
    policy: ActivityPolicy = Field(
        default_factory=ActivityPolicy, description="Activity policy (retries/timeouts/heartbeat)"
    )


class ReportDraft(BaseModel):
    """A reference to the report draft: **the text lives in a file**, the history carries only the reference.

    `analyze_activity` writes the markdown report to `draft_path` and returns this light
    reference so that the large text never reaches the Temporal history (payload boundary).
    `publish_report` reads the draft by path and publishes it.
    """

    model_config = ConfigDict(frozen=True)

    report_id: str = Field(description="Stable report id = sha1(period)")
    period: str = Field(description="The report period")
    title: str = Field(description="The report title")
    draft_path: str = Field(description="The markdown draft file path (outside the history)")
    corpus_hash: str = Field(description="sha1 of the frozen document_id list")
    documents_covered: int = Field(ge=0, description="How many documents were actually read")
    documents_total: int = Field(ge=0, description="How many documents were in the scope")
    status: ReportStatus = Field(default="completed", description="completed | partial")


class ReportRequest(BaseModel):
    """The `TopicReportWorkflow` input: the period and the Activity policy (retries/timeouts).

    `period` is a string formed by the Schedule/CLI (e.g. `2026-12-13T02:00`). The Workflow
    does not compute it via `datetime.now()` (otherwise a retry would yield a different
    period and a second report); if the period is empty, the Workflow uses the deterministic
    `workflow.now()`.
    """

    model_config = ConfigDict(frozen=True)

    period: str = Field(default="", description="The report period (empty -> workflow.now() fallback)")
    policy: ActivityPolicy = Field(
        default_factory=ActivityPolicy, description="Activity policy (retries/timeouts/heartbeat)"
    )


@beartype
def ingest_batch_key(batch_id: str) -> str:
    """The ingest batch durable key (set by the Activity on success, read by the detector)."""
    return f"ingest:{batch_id}"


@beartype
def report_period_key(period: str) -> str:
    """The report period durable key (set by the Activity after publication)."""
    return f"report:{period}"


__all__ = [
    "ANALYZE_ACTIVITY_NAME",
    "FREEZE_SCOPE_ACTIVITY_NAME",
    "INGEST_ACTIVITY_NAME",
    "PUBLISH_REPORT_ACTIVITY_NAME",
    "ActivityPolicy",
    "AnalyzeRequest",
    "IngestRequest",
    "IngestStatus",
    "IngestSummary",
    "ReportDraft",
    "ReportRef",
    "ReportRequest",
    "ReportScope",
    "ReportStatus",
    "ingest_batch_key",
    "report_period_key",
]
