"""Detector of new files: periodic scan, stability check, and deduplication by key.

The deterministic core of auto-ingest runs **outside** Temporal. The detector:

1. periodically scans `workspace/input/` recursively (only `.md`/`.txt`);
2. checks file **stability** — the size and mtime stay unchanged for
   `TEMPORAL_STABILITY_SECONDS` (files with temporary names `.tmp`/`.part`/`~` are skipped
   as a temp-rename heuristic);
3. assembles a batch of new stable files and computes a **deterministic** `batch_id`
   (a hash of the relative-path set);
4. **reads** the durable key `StateStore.has_operation("ingest:<batch_id>")` and skips
   already-processed batches. **The detector does not set the key itself** — the Activity
   sets it after a successful L0/L1/L2 write, so a Workflow failure never loses a file.

**Rescan-on-restart:** the key lives in SQLite (`StateStore`), not in memory, so after a
crash the detector sees the unprocessed files again (no key yet) and restarts the ingest.
The core (`scan`/`pending`) is tested without Temporal.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from beartype import beartype

from anlp_harness.state import StateStore
from anlp_temporal.config import TemporalSettings, temporal_settings
from anlp_temporal.contracts import ingest_batch_key

# Extensions treated as corpus documents (same as Lab 03).
INPUT_SUFFIXES: tuple[str, ...] = (".md", ".txt")

# Signs of an unfinished file write (temp-rename): skipped.
TEMP_SUFFIXES: tuple[str, ...] = (".tmp", ".part", ".crdownload", ".swp", ".filepart")

# The StateStore task id: one per lab (keys are unique within it).
# The detector reads the key; the ingest Activity sets it with the same task_id.
STATE_TASK_ID = "lab04-temporal"


@dataclass(frozen=True)
class FileFingerprint:
    """A file snapshot: relative path, size, and mtime."""

    relative_path: str
    size: int
    mtime: float


@dataclass(frozen=True)
class DetectedBatch:
    """A batch ready for ingest: a deterministic id and a file list."""

    batch_id: str
    folder: str
    files: tuple[str, ...]

    @property
    def count(self) -> int:
        """Number of files in the batch."""
        return len(self.files)


@dataclass(frozen=True)
class ScanOutcome:
    """The result of one scan: a batch (if any) plus stable/unstable/skipped files."""

    batch: DetectedBatch | None
    stable: tuple[FileFingerprint, ...]
    unstable: tuple[FileFingerprint, ...]
    skipped: tuple[str, ...]


@beartype
def is_candidate(path: Path) -> bool:
    """Whether the file is a corpus document (extension and not a temporary name)."""
    suffix = path.suffix.lower()
    if suffix not in INPUT_SUFFIXES:
        return False
    name = path.name
    if name.startswith(".") or name.startswith("~"):
        return False
    return suffix not in TEMP_SUFFIXES


@beartype
def iter_input_files(input_dir: Path) -> list[Path]:
    """Recursively collect document files in the input folder (sorted)."""
    if not input_dir.exists():
        return []
    return sorted(path for path in input_dir.rglob("*") if path.is_file() and is_candidate(path))


@beartype
def iter_skipped_files(input_dir: Path) -> list[str]:
    """Relative paths of files skipped as unfinished (temp-rename)."""
    if not input_dir.exists():
        return []
    skipped: list[str] = []
    for path in sorted(input_dir.rglob("*")):
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        if suffix in INPUT_SUFFIXES and not is_candidate(path):
            skipped.append(path.relative_to(input_dir).as_posix())
        elif suffix in TEMP_SUFFIXES:
            skipped.append(path.relative_to(input_dir).as_posix())
    return skipped


@beartype
def fingerprint(path: Path, root: Path) -> FileFingerprint:
    """Take a file fingerprint relative to the input root."""
    stat = path.stat()
    return FileFingerprint(
        relative_path=path.relative_to(root).as_posix(),
        size=stat.st_size,
        mtime=stat.st_mtime,
    )


@beartype
def batch_id_for(relative_paths: Iterable[str]) -> str:
    """The deterministic `batch_id` — SHA-1 of the sorted path set."""
    digest = hashlib.sha1()
    for relative in sorted(relative_paths):
        digest.update(relative.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()[:16]


class StabilityTracker:
    """Tracks whether file `(size, mtime)` values stay unchanged between scans.

    A file is stable once its fingerprint has not changed for `stability_seconds`. A change
    in size or mtime restarts the window. Vanished files are forgotten. The state lives in
    process memory; the detector survives a restart through rescan-on-restart.
    """

    def __init__(self) -> None:
        # relative_path -> (size, mtime, time of the first observation of the fingerprint)
        self._first_seen: dict[str, tuple[int, float, float]] = {}

    @beartype
    def observe(
        self,
        fingerprints: Iterable[FileFingerprint],
        *,
        now: float,
        stability_seconds: float,
    ) -> tuple[tuple[FileFingerprint, ...], tuple[FileFingerprint, ...]]:
        """Split fingerprints into stable and unstable, updating the state.

        A file is stable once its `(size, mtime)` fingerprint has not changed for longer
        than `stability_seconds`. A first observation or a change restarts the window. With
        `stability_seconds == 0`, a file is stable immediately.
        """
        stable: list[FileFingerprint] = []
        unstable: list[FileFingerprint] = []
        seen: set[str] = set()
        for item in fingerprints:
            seen.add(item.relative_path)
            previous = self._first_seen.get(item.relative_path)
            if previous is None or (previous[0], previous[1]) != (item.size, item.mtime):
                # First observation or the file changed — the window starts now.
                self._first_seen[item.relative_path] = (item.size, item.mtime, now)
                observed_at = now
            else:
                observed_at = previous[2]
            if now - observed_at >= stability_seconds:
                stable.append(item)
            else:
                unstable.append(item)
        for vanished in set(self._first_seen) - seen:
            del self._first_seen[vanished]
        return tuple(stable), tuple(unstable)

    @beartype
    def reset(self) -> None:
        """Forget all observations (for example, before a clean run)."""
        self._first_seen.clear()


@beartype
def folder_for(settings: TemporalSettings) -> str:
    """The input folder relative to the workspace root (what `run_ingestion` expects)."""
    return settings.input_dir.relative_to(settings.workspace_root).as_posix()


class Detector:
    """The new-file detector: scan, stability, and durable-key read.

    `store` is an optional `StateStore` (Lab 02). When set, `pending` skips batches whose
    `ingest:<batch_id>` key already exists. `_submitted` remembers batches sent by this
    process (in-flight deduplication); after a restart the memory is empty, so the detector
    sees the file again if the key has not been set yet.
    """

    def __init__(
        self,
        settings: TemporalSettings,
        *,
        store: StateStore | None = None,
        task_id: str = STATE_TASK_ID,
    ) -> None:
        self.settings = settings
        self.store = store
        self.task_id = task_id
        self._tracker = StabilityTracker()
        self._submitted: set[str] = set()

    @beartype
    def scan(self, *, now: float | None = None) -> ScanOutcome:
        """One scan: fingerprints, stability, and batch assembly."""
        root = self.settings.input_dir
        moment = time.monotonic() if now is None else now
        fingerprints = [fingerprint(path, root) for path in iter_input_files(root)]
        stable, unstable = self._tracker.observe(
            fingerprints, now=moment, stability_seconds=self.settings.stability_seconds
        )
        batch: DetectedBatch | None = None
        if stable:
            files = tuple(sorted(item.relative_path for item in stable))
            batch = DetectedBatch(
                batch_id=batch_id_for(files),
                folder=folder_for(self.settings),
                files=files,
            )
        return ScanOutcome(
            batch=batch,
            stable=stable,
            unstable=unstable,
            skipped=tuple(iter_skipped_files(root)),
        )

    @beartype
    def is_processed(self, batch_id: str) -> bool:
        """Whether the `ingest:<batch_id>` durable key exists (read here, set by the Activity)."""
        if self.store is None:
            return False
        return self.store.has_operation(self.task_id, ingest_batch_key(batch_id))

    @beartype
    def pending(self, *, now: float | None = None) -> DetectedBatch | None:
        """The batch to start: it has files, no key, and has not been submitted yet."""
        batch = self.scan(now=now).batch
        if batch is None:
            return None
        if batch.batch_id in self._submitted:
            return None
        if self.is_processed(batch.batch_id):
            return None
        return batch

    @beartype
    def mark_submitted(self, batch: DetectedBatch) -> None:
        """Remember that the batch was sent to ingest (in-flight deduplication)."""
        self._submitted.add(batch.batch_id)


@beartype
def detect_once(
    settings: TemporalSettings | None = None,
    *,
    store: StateStore | None = None,
    now: float | None = None,
) -> ScanOutcome:
    """A single detector pass (for the `detect-once` CLI command and tests)."""
    cfg = settings if settings is not None else temporal_settings()
    detector = Detector(cfg, store=store)
    return detector.scan(now=now)


@beartype
def iter_watch(
    settings: TemporalSettings,
    *,
    store: StateStore | None = None,
    interval: float | None = None,
    now: float | None = None,
) -> Iterator[DetectedBatch]:
    """An infinite generator of new batches (the basis of `detect-watch`).

    Each iteration scans, yields the pending batch, and marks it submitted. The pause between
    scans is `interval` (default `TEMPORAL_INGEST_INTERVAL_SECONDS`).
    """
    detector = Detector(settings, store=store)
    pause = settings.ingest_interval_seconds if interval is None else interval
    while True:
        batch = detector.pending(now=now)
        if batch is not None:
            detector.mark_submitted(batch)
            yield batch
        time.sleep(pause)


__all__ = [
    "INPUT_SUFFIXES",
    "STATE_TASK_ID",
    "TEMP_SUFFIXES",
    "DetectedBatch",
    "Detector",
    "FileFingerprint",
    "ScanOutcome",
    "StabilityTracker",
    "batch_id_for",
    "detect_once",
    "fingerprint",
    "folder_for",
    "is_candidate",
    "iter_input_files",
    "iter_skipped_files",
    "iter_watch",
]
