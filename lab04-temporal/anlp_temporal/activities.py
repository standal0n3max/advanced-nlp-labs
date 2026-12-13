"""Lab 04 Activities (ingest and reports): all I/O lives outside the Workflow sandbox.

The Temporal boundary holds: `workflows.py` only coordinates, while every interaction with
the LLM, ES, and the file system happens here.

**`ingest_activity`:**

1. resolves the input folder inside `workspace` (`safe_path`);
2. **organizes** ready files from `workspace/input/` into the corpus `workspace/data/`
   (a deterministic move; names are preserved and a conflict gets a `-N` suffix);
3. runs Lab 03 ingestion (`anlp_nav.ingest.run_ingestion`) with
   `settings=settings_for_lab("lab04-temporal")` and `thread_id=f"ingest:{batch_id}"`;
4. updates the **processing status** in the Lab 01-compatible `catalog.json`
   (`anlp_agent.catalog.Catalog`) — `indexed`/`error`;
5. **last**, sets the durable key `ingest:<batch_id>` in the `StateStore` (the shared
   `task_id = "lab04-temporal"` that the detector reads). The key comes after success, not
   before: a failed run never loses the file — the detector sees it again (rescan-on-restart).

**Reports:**

- `freeze_scope_activity` — freeze the `document_id` list from L0 (`anlp_l0`);
- `analyze_activity` — walk L1 of every document in scope with the Lab 03 main agent inside
  the Lab 02 harness, build the markdown topic report, and **write the draft to a file**;
  only the light `ReportDraft` reaches the Temporal history (payload boundary);
- `publish_report_activity` — publish the report (file + `anlp_l0_reports` +
  `_reports/index.json`) and **then** set the durable key `report:<period>`.

Activities are **idempotent**: `document_id`/`fragment_id` are stable, the ES write uses
stable `_id` values, and the report is published by `report_id=sha1(period)`, so a repeat run
overwrites the same records instead of duplicating them. A periodic `activity.heartbeat()`
keeps `heartbeat_timeout` alive so that a Worker restart shows up quickly (without waiting
for `start_to_close_timeout`).
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from beartype import beartype
from langchain_core.messages import AIMessage, BaseMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from temporalio import activity
from anlp_agent.catalog import Catalog
from anlp_core.paths import relative_to_root, safe_path
from anlp_core.schemas import IndexingStatus
from anlp_core.trace import Tracer
from anlp_harness.budgets import BudgetLedger
from anlp_harness.cancel import token_from_deadline
from anlp_harness.checkpoints import open_checkpointer
from anlp_harness.config import harness_settings
from anlp_harness.harness import build_harness, default_limits
from anlp_harness.state import StateStore
from anlp_nav.config import nav_settings
from anlp_nav.es_backend import elastic_backend
from anlp_nav.ingest import run_ingestion
from anlp_nav.levels import iter_corpus_files
from anlp_nav.search_tools import build_search_tools
from anlp_temporal.config import TemporalSettings, temporal_settings
from anlp_temporal.contracts import (
    ANALYZE_ACTIVITY_NAME,
    FREEZE_SCOPE_ACTIVITY_NAME,
    INGEST_ACTIVITY_NAME,
    PUBLISH_REPORT_ACTIVITY_NAME,
    AnalyzeRequest,
    IngestRequest,
    IngestStatus,
    IngestSummary,
    ReportDraft,
    ReportRef,
    ReportRequest,
    ReportScope,
    ReportStatus,
    ingest_batch_key,
    report_period_key,
)
from anlp_temporal.detect import STATE_TASK_ID, iter_input_files
from anlp_temporal.prompt import report_user_message, topic_review_prompt
from anlp_temporal.reports import (
    ReportIndexClient,
    freeze_scope,
    publish_report,
    report_id_for,
)


@dataclass(frozen=True)
class IngestOutcome:
    """The result of a batch ingest (internal, before wrapping into `IngestSummary`)."""

    documents: int
    fragments: int
    status: IngestStatus


# The ingest runner type: lets deterministic tests replace the heavy part
# (Workflow/Activity run without LLM/ES).
IngestRunner = Callable[[TemporalSettings, str, str], Awaitable[IngestOutcome]]


@beartype
def resolve_folder(settings: TemporalSettings, folder: str) -> Path:
    """Resolve the input folder inside `workspace` (guards against path escape)."""
    return safe_path(settings.workspace_root, folder, must_exist=True)


@beartype
def unique_target(data_dir: Path, name: str) -> Path:
    """A free corpus path: the name is preserved, a conflict gets a `-N` suffix."""
    target = data_dir / name
    if not target.exists():
        return target
    stem = Path(name).stem
    suffix = Path(name).suffix
    index = 1
    while True:
        candidate = data_dir / f"{stem}-{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


@beartype
def organize_files(input_dir: Path, data_dir: Path) -> list[str]:
    """Move ready files from `input` into the corpus `data`; return their paths.

    The move is idempotent: after a successful ingest `input` is empty and a repeat call
    does nothing. The already-organized corpus is re-indexed idempotently by the Lab 03
    `ingest_folder` (stable `document_id`).
    """
    data_dir.mkdir(parents=True, exist_ok=True)
    moved: list[str] = []
    for path in iter_input_files(input_dir):
        target = unique_target(data_dir, path.name)
        path.replace(target)
        moved.append(relative_to_root(data_dir, target))
    return moved


@beartype
def register_corpus(settings: TemporalSettings, *, status: IndexingStatus) -> int:
    """Register the corpus files in the Lab 01 catalog with a processing status.

    Idempotent: `Catalog.register` looks the entry up by the current path and keeps the
    `document_id`, so a repeat call creates no duplicates and changes no IDs.
    """
    data_dir = settings.data_dir
    catalog = Catalog(root_override=settings.workspace_root)
    count = 0
    # `_reports/` is the service folder for reports: it is not registered in the corpus catalog.
    for path in iter_corpus_files(data_dir, exclude_dirs=(settings.reports_dir,)):
        relative = relative_to_root(data_dir, path)
        parts = Path(relative).parts
        category = parts[0] if len(parts) > 1 else "root"
        catalog.register(path, title=Path(relative).stem, category=category, status=status)
        count += 1
    return count


@beartype
def open_state_store(settings: TemporalSettings) -> StateStore:
    """Open the lab's shared `StateStore` (durable keys for ingest)."""
    settings.base.runtime_dir.mkdir(parents=True, exist_ok=True)
    return StateStore(settings.base.runtime_dir / "task_state.sqlite")


@beartype
def open_tracer(settings: TemporalSettings, batch_id: str, *, prefix: str = "ingest") -> Tracer:
    """The run tracer (`traces/<prefix>-<label>-<run_id>.jsonl`).

    `prefix` is `ingest` for an auto-ingest batch and `report` for topic analysis.
    """
    traces_dir = settings.base.traces_dir
    traces_dir.mkdir(parents=True, exist_ok=True)
    return Tracer(traces_dir, label=f"{prefix}-{batch_id}")


@beartype
async def run_ingest(
    settings: TemporalSettings, folder: str, batch_id: str
) -> IngestOutcome:
    """Ingest a batch: organize → Lab 03 ingestion → status → durable key.

    Order matters: the key is set **last** (after the L0/L1/L2 write and the status). On
    error the catalog gets status `error` and no key is set — no file is lost.

    `run_ingestion` expects a path **relative** to the workspace root (it calls
    `safe_path(root, str(folder))` internally), so we never pass an absolute path.
    """
    input_dir = resolve_folder(settings, folder)
    relative_folder = relative_to_root(settings.workspace_root, input_dir)
    data_dir = settings.data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    store = open_state_store(settings)
    tracer = open_tracer(settings, batch_id)
    try:
        organize_files(input_dir, data_dir)
        try:
            result = await run_ingestion(
                Path(relative_folder),
                settings.base,
                tracer=tracer,
                thread_id=f"ingest:{batch_id}",
                # The service reports folder `_reports/` must not reach `anlp_l0`
                # (reports stay out of the analysis input).
                exclude_dirs=(settings.reports_dir,),
            )
        except Exception:
            register_corpus(settings, status="error")
            raise
        status: IngestStatus = "completed" if result.documents > 0 else "partial"
        register_corpus(settings, status="indexed")
        store.mark_operation(STATE_TASK_ID, ingest_batch_key(batch_id))
        return IngestOutcome(
            documents=result.documents, fragments=result.fragments, status=status
        )
    finally:
        store.close()


async def _default_ingest_runner(
    settings: TemporalSettings, folder: str, batch_id: str
) -> IngestOutcome:
    """The default runner: real Lab 03 ingestion (LLM/ES/FS)."""
    return await run_ingest(settings, folder, batch_id)


# The current ingest runner (replaced in tests via `set_ingest_runner`).
_ingest_runner: IngestRunner = _default_ingest_runner


@beartype
def set_ingest_runner(runner: IngestRunner | None) -> None:
    """Replace the ingest runner (tests: without LLM/ES) or restore the default."""
    global _ingest_runner
    _ingest_runner = runner if runner is not None else _default_ingest_runner


@asynccontextmanager
async def _heartbeat_loop(interval: float, *details: object) -> AsyncGenerator[None, None]:
    """Periodically send `activity.heartbeat()` during long work.

    The first heartbeat is sent immediately (the Activity has started), then every
    `interval` seconds. Without it, killing the Worker would wait for the full
    `start_to_close_timeout` and a restart would take unreproducibly long to show up.
    """
    activity.heartbeat(*details)

    async def beat() -> None:
        while True:
            await asyncio.sleep(interval)
            activity.heartbeat(*details)

    task = asyncio.create_task(beat())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


@activity.defn(name=INGEST_ACTIVITY_NAME)
@beartype
async def ingest_activity(request: IngestRequest) -> IngestSummary:
    """The ingest Activity: run the runner and return a summary for the Workflow.

    Settings are read here (the Activity is not sandboxed), so the Workflow stays
    deterministic and imports only `contracts`/`temporalio`.
    """
    settings = temporal_settings()
    interval = max(request.policy.heartbeat_seconds / 3.0, 1.0)
    async with _heartbeat_loop(interval, "ingest", request.batch_id):
        outcome = await _ingest_runner(settings, request.folder, request.batch_id)
    return IngestSummary(
        documents=outcome.documents,
        fragments=outcome.fragments,
        batch_id=request.batch_id,
        status=outcome.status,
    )


# --- Reports: scope freeze, topic analysis, report publication ---

# The regex for source references in the agent answer (document_id/fragment_id), used to
# estimate coverage from the documents actually read.
_REF_RE = re.compile(r'"(document_id|fragment_id)":\s*"([^"]+)"')


@dataclass(frozen=True)
class AnalysisOutcome:
    """The result of topic analysis (internal, before wrapping into `ReportDraft`)."""

    report_markdown: str
    title: str
    documents_covered: int
    documents_total: int
    status: ReportStatus


# The analysis runner type: lets tests replace the heavy part (LLM/ES).
AnalyzeRunner = Callable[[TemporalSettings, str, ReportScope], Awaitable[AnalysisOutcome]]

# The scope-freeze runner type: lets tests replace the L0 (ES) read.
FreezeRunner = Callable[[TemporalSettings], Awaitable[ReportScope]]


@beartype
def report_draft_path(settings: TemporalSettings, period: str) -> Path:
    """The path to the report draft file (the large text stays out of the Temporal history)."""
    return settings.reports_path / f"draft_{period}.md"


@beartype
def _last_answer(messages: Sequence[BaseMessage]) -> str:
    """The last substantive assistant message (the report body)."""
    for message in reversed(messages):
        if isinstance(message, AIMessage) and not message.tool_calls:
            content = message.content
            text = content if isinstance(content, str) else str(content)
            if text.strip():
                return text
    return ""


@beartype
def _paused(messages: Sequence[BaseMessage]) -> bool:
    """Whether the run was paused by budget or cancellation (the `[PAUSED]` marker)."""
    return any(
        isinstance(message, AIMessage) and "[PAUSED]" in str(message.content)
        for message in messages
    )


@beartype
async def _build_report_harness(
    settings: TemporalSettings,
    *,
    period: str,
    total: int,
    checkpointer: BaseCheckpointSaver[Any],
    tracer: Tracer,
) -> Any:
    """Build the topic-analysis harness with the corpus-level prompt (no delegation).

    The Lab 03 `build_main_agent` uses the shared `main_prompt()` ("answer the question"),
    whereas topic analysis is a **corpus review**. So we build the Lab 02 harness directly:
    the Lab 03 search tools (`build_search_tools`) plus our `topic_review_prompt`. We wire
    no delegation: the review runs in one agent so that scope coverage stays observable
    rather than hidden inside nested runs.
    """
    hs = harness_settings()
    nav_cfg = nav_settings(base=settings.base)
    backend = elastic_backend(nav_cfg)
    settings.base.runtime_dir.mkdir(parents=True, exist_ok=True)
    ledger = BudgetLedger(
        settings.base.runtime_dir / "budgets.sqlite",
        default_limits(hs),
        task_id=f"report:{period}",
    )
    token = token_from_deadline(hs.task_deadline_seconds)
    tools = build_search_tools(backend, nav_cfg)
    return await build_harness(
        settings=settings.base,
        harness=hs,
        checkpointer=checkpointer,
        tracer=tracer,
        include_mcp=False,
        token=token,
        ledger=ledger,
        task_id=f"report:{period}",
        extra_tools=tools,
        system_prompt=topic_review_prompt(period=period, documents_total=total),
    )


@beartype
def coverage_from_trace(tracer: Tracer) -> set[str]:
    """The `document_id` values read by the tools, taken from the run's JSONL trace.

    We read the trace `tool_result` events: the final messages lose references through
    compaction, while the trace records every tool result.
    """
    found: set[str] = set()
    if not tracer.path.exists():
        return found
    for line in tracer.path.read_text(encoding="utf-8").splitlines():
        try:
            parsed: object = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(parsed, dict):
            continue
        record = cast("dict[str, object]", parsed)
        if record.get("kind") != "tool_result":
            continue
        text = str(record.get("result", ""))
        for kind, value in _REF_RE.findall(text):
            if kind == "document_id":
                found.add(value)
    return found


@beartype
async def run_analysis(
    settings: TemporalSettings, period: str, scope: ReportScope
) -> AnalysisOutcome:
    """Analyze topics: the agent walks L1/L2 of the corpus scope and builds a markdown report.

    The scope is frozen (a `document_id` list), so even if the corpus grew the analysis
    reads the same set. The heavy assembly (ES backend, harness, checkpointer) lives here,
    keeping the Workflow deterministic. Coverage is estimated from the `document_id` values
    the tools actually read (from the trace, not the final messages, which compaction
    collapses); unread documents and `[PAUSED]` yield `partial`.
    """
    total = len(scope.document_ids)
    tracer = open_tracer(settings, period, prefix="report")
    async with open_checkpointer(settings.base.runtime_dir) as saver:
        harness = await _build_report_harness(
            settings, period=period, total=total, checkpointer=saver, tracer=tracer
        )
        message = report_user_message(period=period, documents_total=total)
        result = await harness.run_turn(message, thread_id=f"report:{period}")
    raw_messages = result.get("messages", [])
    messages: list[BaseMessage] = (
        cast("list[BaseMessage]", raw_messages) if isinstance(raw_messages, list) else []
    )
    read_ids = coverage_from_trace(tracer)
    markdown = _last_answer(messages)
    covered = len(read_ids & set(scope.document_ids))
    status: ReportStatus = (
        "partial" if _paused(messages) or not markdown or covered < total else "completed"
    )
    return AnalysisOutcome(
        report_markdown=markdown,
        title=f"Corpus topics ({period})",
        documents_covered=covered,
        documents_total=total,
        status=status,
    )


async def _default_analyze_runner(
    settings: TemporalSettings, period: str, scope: ReportScope
) -> AnalysisOutcome:
    """The default runner: real topic analysis (LLM/ES)."""
    return await run_analysis(settings, period, scope)


# The current analysis runner (replaced in tests via `set_analyze_runner`).
_analyze_runner: AnalyzeRunner = _default_analyze_runner


@beartype
def set_analyze_runner(runner: AnalyzeRunner | None) -> None:
    """Replace the topic-analysis runner (tests: without LLM/ES) or restore the default."""
    global _analyze_runner
    _analyze_runner = runner if runner is not None else _default_analyze_runner


async def _default_freeze_runner(settings: TemporalSettings) -> ReportScope:
    """The default runner: real scope freeze (reading L0 from ES)."""
    return freeze_scope(settings)


# The current scope-freeze runner (replaced in tests via `set_freeze_runner`).
_freeze_runner: FreezeRunner = _default_freeze_runner


@beartype
def set_freeze_runner(runner: FreezeRunner | None) -> None:
    """Replace the scope-freeze runner (tests: without ES) or restore the default."""
    global _freeze_runner
    _freeze_runner = runner if runner is not None else _default_freeze_runner


# The report-index client (taken from `anlp_core.es` by default; tests replace it).
_report_index_client: ReportIndexClient | None = None


@beartype
def set_report_index_client(client: ReportIndexClient | None) -> None:
    """Replace the report-publication ES client (tests: without ES) or restore the default."""
    global _report_index_client
    _report_index_client = client


@beartype
def should_fail_once(settings: TemporalSettings, period: str) -> bool:
    """Whether this is the first analysis run for the period with `LAB04_FAIL_ANALYZE_ONCE` on.

    A reproducible failure/retry trace: the analysis Activity fails once, then passes. The
    attempt counter is the durable key `analyze-fail:<period>` in the `StateStore` (it
    survives a restart). Returns `True` once per period.
    """
    if not settings.fail_analyze_once:
        return False
    store = open_state_store(settings)
    try:
        first = not store.has_operation(STATE_TASK_ID, f"analyze-fail:{period}")
        if first:
            store.mark_operation(STATE_TASK_ID, f"analyze-fail:{period}")
        return first
    finally:
        store.close()


@activity.defn(name=FREEZE_SCOPE_ACTIVITY_NAME)
@beartype
async def freeze_scope_activity(period: str) -> ReportScope:
    """The scope-freeze Activity: the sorted `document_id` values from L0 (`anlp_l0`)."""
    settings = temporal_settings()
    interval = max(settings.heartbeat_seconds / 3.0, 1.0)
    async with _heartbeat_loop(interval, "freeze_scope", period):
        return await _freeze_runner(settings)


@activity.defn(name=ANALYZE_ACTIVITY_NAME)
@beartype
async def analyze_activity(request: AnalyzeRequest) -> ReportDraft:
    """The topic-analysis Activity: the runner builds the report, the draft is written to a file.

    It returns a light `ReportDraft` (the draft path), not the text — the large report never
    enters the Temporal history (payload boundary). A periodic heartbeat keeps
    `heartbeat_timeout` alive.
    """
    settings = temporal_settings()
    if should_fail_once(settings, request.period):
        raise RuntimeError(
            f"LAB04_FAIL_ANALYZE_ONCE: analysis for {request.period} fails once"
        )
    interval = max(request.policy.heartbeat_seconds / 3.0, 1.0)
    async with _heartbeat_loop(interval, "analyze", request.period):
        outcome = await _analyze_runner(settings, request.period, request.scope)
    draft_path = report_draft_path(settings, request.period)
    draft_path.parent.mkdir(parents=True, exist_ok=True)
    draft_path.write_text(outcome.report_markdown, encoding="utf-8")
    return ReportDraft(
        report_id=report_id_for(request.period),
        period=request.period,
        title=outcome.title,
        draft_path=relative_to_root(settings.data_dir, draft_path),
        corpus_hash=request.scope.corpus_hash,
        documents_covered=outcome.documents_covered,
        documents_total=outcome.documents_total,
        status=outcome.status,
    )


@activity.defn(name=PUBLISH_REPORT_ACTIVITY_NAME)
@beartype
async def publish_report_activity(request: ReportRequest, draft: ReportDraft) -> ReportRef:
    """The report-publication Activity: file + `anlp_l0_reports` + `index.json` + key.

    The text comes from the draft file (`draft.draft_path`). The durable key
    `report:<period>` is set **after** a successful publication: a repeat run creates no
    second report, and a failed run loses nothing (rescan/retry replays it).
    """
    settings = temporal_settings()
    draft_file = settings.data_dir / draft.draft_path
    markdown = draft_file.read_text(encoding="utf-8")
    ref = publish_report(
        settings,
        period=request.period,
        title=draft.title,
        markdown=markdown,
        corpus_hash=draft.corpus_hash,
        documents_covered=draft.documents_covered,
        documents_total=draft.documents_total,
        status=draft.status,
        client=_report_index_client,
    )
    store = open_state_store(settings)
    try:
        store.mark_operation(STATE_TASK_ID, report_period_key(request.period))
    finally:
        store.close()
    return ref


__all__ = [
    "AnalysisOutcome",
    "AnalyzeRunner",
    "IngestOutcome",
    "IngestRunner",
    "analyze_activity",
    "coverage_from_trace",
    "freeze_scope_activity",
    "ingest_activity",
    "open_state_store",
    "open_tracer",
    "organize_files",
    "publish_report_activity",
    "register_corpus",
    "report_draft_path",
    "resolve_folder",
    "run_analysis",
    "run_ingest",
    "set_analyze_runner",
    "set_freeze_runner",
    "set_ingest_runner",
    "set_report_index_client",
    "should_fail_once",
    "unique_target",
]
