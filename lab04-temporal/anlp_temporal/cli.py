"""Lab 04 CLI — detector, Temporal ingest, and Schedule/reports.

Commands:

- `detect-once` — a single detector pass: scan `workspace/input/`, check stability, assemble
  a batch, and print the result (for tests/demos);
- `detect-watch` — the detector loop: print new batches as stable files appear;
- `worker` — run the Temporal Worker (Workflows + Activities) until cancelled;
- `start-ingest --folder <folder>` — manually start `IngestWorkflow` for a demo/test:
  assemble a batch from the folder's ready files, start the Workflow with deduplication
  (`USE_EXISTING` + `REJECT_DUPLICATE`), and await the summary;
- `schedule-create [--interval <seconds>]` — create the topic-report schedule, with the
  interval from `TEMPORAL_REPORT_INTERVAL_SECONDS`;
- `schedule-list` — list schedules (id, interval, paused);
- `schedule-trigger` — an immediate schedule run (demo/test);
- `schedule-pause` — pause the schedule (keeping history);
- `schedule-stop` — delete the schedule;
- `reports` — the `_reports/index.json` registry (history plus `latest`);
- `reports-open <report_id>` — print the markdown report for `report_id`;
- `status` — a summary: the report registry plus schedule state (when the server is reachable).

Every CLI call is a new process; durable keys live in SQLite
(`runtime/lab04-temporal/task_state.sqlite`) and survive restarts. Settings come from
`settings_for_lab("lab04-temporal")` (path isolation — a Lab 02 pitfall: otherwise paths
drift into Lab 01).
"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Sequence
from typing import Any

from beartype import beartype
from temporalio.client import Client
from temporalio.exceptions import WorkflowAlreadyStartedError

from anlp_core.paths import relative_to_root, safe_path
from anlp_harness.state import StateStore
from anlp_temporal.client import connect_temporal, start_ingest, workflow_id_for
from anlp_temporal.config import TemporalSettings, temporal_settings
from anlp_temporal.contracts import ingest_batch_key
from anlp_temporal.detect import (
    STATE_TASK_ID,
    Detector,
    ScanOutcome,
    batch_id_for,
    iter_input_files,
)
from anlp_temporal.reports import reports_list, reports_open
from anlp_temporal.schedules import (
    create_schedule,
    list_schedules,
    pause_schedule,
    stop_schedule,
    trigger_schedule,
)
from anlp_temporal.worker import run_worker


@beartype
def _dump(value: Any) -> str:
    """Serialize a value into readable JSON."""
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


@beartype
def _state_store(settings: TemporalSettings) -> StateStore:
    """Open the lab's shared StateStore (durable keys for ingest)."""
    settings.base.runtime_dir.mkdir(parents=True, exist_ok=True)
    return StateStore(settings.base.runtime_dir / "task_state.sqlite")


@beartype
def outcome_payload(outcome: ScanOutcome) -> dict[str, Any]:
    """Convert a scan result into a JSON-compatible dictionary."""
    batch: dict[str, Any] | None = None
    if outcome.batch is not None:
        batch = {
            "batch_id": outcome.batch.batch_id,
            "folder": outcome.batch.folder,
            "files": list(outcome.batch.files),
        }
    return {
        "batch": batch,
        "stable": [item.relative_path for item in outcome.stable],
        "unstable": [item.relative_path for item in outcome.unstable],
        "skipped": list(outcome.skipped),
    }


@beartype
def cmd_detect_once(settings: TemporalSettings) -> int:
    """One detector pass: print stable/unstable files and the batch."""
    store = _state_store(settings)
    try:
        detector = Detector(settings, store=store)
        outcome = detector.scan()
        payload = outcome_payload(outcome)
        if outcome.batch is not None:
            processed = detector.is_processed(outcome.batch.batch_id)
            payload["already_processed"] = processed
            payload["action"] = "skip (durable key set)" if processed else "start ingest"
        print(_dump(payload))
        return 0
    finally:
        store.close()


async def run_detect_watch(
    settings: TemporalSettings,
    *,
    interval: float | None,
    max_batches: int | None = None,
    max_scans: int | None = None,
) -> list[dict[str, Any]]:
    """The detector loop: start ingest **itself** for each new stable batch.

    This is auto-ingest: the detector does not merely print a batch but starts
    `IngestWorkflow` (deduplication `USE_EXISTING`/`REJECT_DUPLICATE`), so files reach the
    corpus **without a manual** `start-ingest` command. Returns the list of started batches
    (for tests/demos).

    `max_batches` exits after N started batches; `max_scans` exits after N scan passes (tests
    use it to bound waiting when there are no batches).
    """
    store = _state_store(settings)
    detector = Detector(settings, store=store)
    pause = settings.ingest_interval_seconds if interval is None else interval
    print(f"Watching {settings.input_dir} (interval {pause}s, Ctrl+C to exit)", flush=True)
    started: list[dict[str, Any]] = []
    client: Client | None = None
    scans = 0
    try:
        while True:
            scans += 1
            batch = detector.pending()
            if batch is not None:
                detector.mark_submitted(batch)
                if client is None:
                    client = await connect_temporal(settings)
                try:
                    await start_ingest(client, settings, folder=batch.folder, batch_id=batch.batch_id)
                    action = "ingest"
                except WorkflowAlreadyStartedError:
                    action = "skip (already started)"
                payload: dict[str, Any] = {
                    "batch_id": batch.batch_id,
                    "folder": batch.folder,
                    "files": list(batch.files),
                    "action": action,
                }
                started.append(payload)
                print(_dump(payload), flush=True)
                if max_batches is not None and len(started) >= max_batches:
                    return started
            if max_scans is not None and scans >= max_scans:
                return started
            await asyncio.sleep(pause)
    finally:
        store.close()


@beartype
def cmd_detect_watch(settings: TemporalSettings, *, interval: float | None) -> int:
    """The detector loop: start ingest for new batches until Ctrl+C."""
    try:
        asyncio.run(run_detect_watch(settings, interval=interval))
    except KeyboardInterrupt:
        return 130
    return 0


@beartype
def normalize_folder(settings: TemporalSettings, folder: str) -> str:
    """Normalize the input folder: accept both `input` and `workspace/input`.

    `run_ingestion`/`safe_path` expect a path **relative to the workspace root**, while
    documentation and gates use the `workspace/input` form. We strip the leading root name so
    both forms work.
    """
    cleaned = folder.strip().strip("/\\")
    root_name = settings.workspace_root.name
    if cleaned == root_name:
        return "."
    prefix = f"{root_name}/"
    if cleaned.startswith(prefix):
        return cleaned[len(prefix) :]
    return cleaned


@beartype
def ingest_batch(
    settings: TemporalSettings, folder: str
) -> tuple[str, tuple[str, ...]] | None:
    """Assemble the batch of the folder's ready files: `(batch_id, relative names)` or `None`."""
    resolved = safe_path(settings.workspace_root, normalize_folder(settings, folder), must_exist=True)
    files = iter_input_files(resolved)
    if not files:
        return None
    names = tuple(sorted(relative_to_root(resolved, path) for path in files))
    return batch_id_for(names), names


@beartype
async def run_ingest_for_folder(settings: TemporalSettings, *, folder: str) -> dict[str, Any]:
    """The `start-ingest` core: assemble the batch, check the key, start the Workflow, await it.

    Returns the payload to print (including the durable-key skip flag).
    """
    normalized = normalize_folder(settings, folder)
    batch = ingest_batch(settings, folder)
    if batch is None:
        return {"folder": normalized, "files": [], "action": "nothing to ingest"}
    batch_id, names = batch
    store = _state_store(settings)
    try:
        already = store.has_operation(STATE_TASK_ID, ingest_batch_key(batch_id))
    finally:
        store.close()
    if already:
        return {
            "folder": normalized,
            "batch_id": batch_id,
            "files": list(names),
            "action": "skip (durable key set)",
        }
    client = await connect_temporal(settings)
    handle = await start_ingest(client, settings, folder=normalized, batch_id=batch_id)
    summary = await handle.result()
    return {
        "folder": normalized,
        "batch_id": batch_id,
        "files": list(names),
        "workflow_id": workflow_id_for(batch_id),
        "summary": summary.model_dump(),
        "action": "ingest",
    }


@beartype
def cmd_start_ingest(settings: TemporalSettings, *, folder: str) -> int:
    """Manually start `IngestWorkflow` for a folder (demo/test): dedup plus awaiting the summary."""
    payload = asyncio.run(run_ingest_for_folder(settings, folder=folder))
    print(_dump(payload))
    return 1 if payload["action"] == "nothing to ingest" else 0


@beartype
def cmd_worker(settings: TemporalSettings) -> int:
    """Run the Temporal Worker until cancelled (Ctrl+C)."""
    try:
        asyncio.run(run_worker(settings))
    except KeyboardInterrupt:
        return 130
    return 0


# --- Schedule and topic reports ---


@beartype
def cmd_schedule_create(settings: TemporalSettings, *, interval: float | None) -> int:
    """Create the report schedule (`TEMPORAL_SCHEDULE_ID`) with the given interval."""
    payload = asyncio.run(_schedule_create(settings, interval=interval))
    print(_dump(payload))
    return 0


async def _schedule_create(
    settings: TemporalSettings, *, interval: float | None
) -> dict[str, Any]:
    """Create the schedule and return its description (id, interval, paused)."""
    client = await connect_temporal(settings)
    handle = await create_schedule(client, settings, interval_seconds=interval)
    schedules = await list_schedules(client)
    current = next((item for item in schedules if item["id"] == handle.id), None)
    every = interval if interval is not None else settings.report_interval_seconds
    return {
        "schedule_id": handle.id,
        "interval_seconds": every,
        "action": "created",
        "schedule": current,
    }


@beartype
def cmd_schedule_list(settings: TemporalSettings) -> int:
    """Print the schedule list (id, interval, paused)."""
    payload = asyncio.run(_schedule_list(settings))
    print(_dump(payload))
    return 0


async def _schedule_list(settings: TemporalSettings) -> list[dict[str, Any]]:
    """List schedules (split out from the synchronous wrapper)."""
    return await list_schedules(await connect_temporal(settings))


@beartype
def cmd_schedule_trigger(settings: TemporalSettings) -> int:
    """Immediately start one schedule run (demo/test)."""
    asyncio.run(_schedule_trigger(settings))
    print(_dump({"schedule_id": settings.schedule_id, "action": "triggered"}))
    return 0


async def _schedule_trigger(settings: TemporalSettings) -> None:
    """Trigger the schedule (split out to keep the synchronous wrapper clean)."""
    await trigger_schedule(await connect_temporal(settings), settings)


@beartype
def cmd_schedule_pause(settings: TemporalSettings, *, note: str = "paused by CLI") -> int:
    """Pause the schedule (runs stop, history is preserved)."""
    asyncio.run(_schedule_pause(settings, note=note))
    print(_dump({"schedule_id": settings.schedule_id, "action": "paused", "note": note}))
    return 0


async def _schedule_pause(settings: TemporalSettings, *, note: str) -> None:
    """Pause the schedule (split out from the synchronous wrapper)."""
    await pause_schedule(await connect_temporal(settings), settings, note=note)


@beartype
def cmd_schedule_stop(settings: TemporalSettings) -> int:
    """Delete the schedule."""
    asyncio.run(_schedule_stop(settings))
    print(_dump({"schedule_id": settings.schedule_id, "action": "stopped"}))
    return 0


async def _schedule_stop(settings: TemporalSettings) -> None:
    """Delete the schedule (split out from the synchronous wrapper)."""
    await stop_schedule(await connect_temporal(settings), settings)


@beartype
def cmd_reports(settings: TemporalSettings) -> int:
    """Print the `_reports/index.json` registry (history plus `latest`)."""
    print(_dump(reports_list(settings)))
    return 0


@beartype
def cmd_reports_open(settings: TemporalSettings, *, report_id: str) -> int:
    """Print the markdown report for `report_id` (exit code 1 when the report is missing)."""
    markdown = reports_open(settings, report_id)
    if markdown is None:
        print(_dump({"report_id": report_id, "action": "not found"}))
        return 1
    print(markdown)
    return 0


@beartype
def cmd_status(settings: TemporalSettings) -> int:
    """The lab summary: the report registry and schedule state (when the server is reachable)."""
    payload: dict[str, Any] = {
        "schedule_id": settings.schedule_id,
        "index_reports": settings.index_reports,
        "reports": reports_list(settings),
    }
    try:
        payload["schedules"] = asyncio.run(_schedule_list(settings))
    except Exception as exc:  # noqa: BLE001 - the CLI status must not fail without a server
        payload["schedules"] = None
        payload["schedules_error"] = str(exc)
    print(_dump(payload))
    return 0


@beartype
def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="anlp-temporal", description="Lab 04 — Temporal: auto-ingest and topic reports"
    )
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("detect-once", help="A single pass of the new-file detector")

    watch = sub.add_parser("detect-watch", help="The new-file detector loop")
    watch.add_argument(
        "--interval", type=float, default=None, help="Pause between scans, seconds"
    )

    sub.add_parser("worker", help="Run the Temporal Worker (Workflows + Activities)")

    start = sub.add_parser("start-ingest", help="Manually start IngestWorkflow for a folder")
    start.add_argument(
        "--folder",
        type=str,
        required=True,
        help="The new-files folder (e.g. input or workspace/input)",
    )

    sched_create = sub.add_parser(
        "schedule-create", help="Create the topic-report schedule"
    )
    sched_create.add_argument(
        "--interval",
        type=float,
        default=None,
        help="The schedule interval in seconds (default TEMPORAL_REPORT_INTERVAL_SECONDS)",
    )

    sub.add_parser("schedule-list", help="List schedules (id, interval, paused)")
    sub.add_parser("schedule-trigger", help="An immediate schedule run (demo)")
    sub.add_parser("schedule-pause", help="Pause the schedule")
    sub.add_parser("schedule-stop", help="Delete the schedule")

    sub.add_parser("reports", help="The report registry (_reports/index.json)")

    reports_open = sub.add_parser("reports-open", help="Print the report for a report_id")
    reports_open.add_argument("report_id", type=str, help="A report_id from the report registry")

    sub.add_parser("status", help="The lab summary: reports and schedule state")
    return parser


@beartype
def main(argv: Sequence[str] | None = None) -> int:
    """The CLI entry point. Return the exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = temporal_settings()
    if args.cmd == "detect-once":
        return cmd_detect_once(settings)
    if args.cmd == "detect-watch":
        return cmd_detect_watch(settings, interval=args.interval)
    if args.cmd == "worker":
        return cmd_worker(settings)
    if args.cmd == "start-ingest":
        return cmd_start_ingest(settings, folder=args.folder)
    if args.cmd == "schedule-create":
        return cmd_schedule_create(settings, interval=args.interval)
    if args.cmd == "schedule-list":
        return cmd_schedule_list(settings)
    if args.cmd == "schedule-trigger":
        return cmd_schedule_trigger(settings)
    if args.cmd == "schedule-pause":
        return cmd_schedule_pause(settings)
    if args.cmd == "schedule-stop":
        return cmd_schedule_stop(settings)
    if args.cmd == "reports":
        return cmd_reports(settings)
    if args.cmd == "reports-open":
        return cmd_reports_open(settings, report_id=args.report_id)
    if args.cmd == "status":
        return cmd_status(settings)
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
