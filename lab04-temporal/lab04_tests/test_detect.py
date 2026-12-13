"""The deterministic detector core: stability, deduplication, rescan-on-restart.

The core is tested **without** Temporal: only the file system and the `StateStore`.
"""

from __future__ import annotations

from pathlib import Path

from anlp_core.config import Settings
from anlp_harness.state import StateStore
from anlp_temporal.config import TemporalEnv, TemporalSettings, temporal_settings
from anlp_temporal.contracts import ingest_batch_key
from anlp_temporal.detect import (
    STATE_TASK_ID,
    Detector,
    FileFingerprint,
    StabilityTracker,
    batch_id_for,
    detect_once,
    is_candidate,
    iter_input_files,
    iter_skipped_files,
)

from .conftest import write_input


def _settings(lab_root: Path, *, stability: float) -> TemporalSettings:
    """Lab 04 settings with the given stability window (for controlling time)."""
    return temporal_settings(
        base=Settings(ANLP_LAB_ROOT=lab_root),
        env=TemporalEnv(TEMPORAL_STABILITY_SECONDS=stability),
    )


# --- file filtering ---


def test_is_candidate_filters_suffix_and_temp_names(tmp_path: Path) -> None:
    """Candidates are only `.md`/`.txt` files without temporary names."""
    assert is_candidate(tmp_path / "a.md")
    assert is_candidate(tmp_path / "b.txt")
    assert not is_candidate(tmp_path / "c.pdf")
    assert not is_candidate(tmp_path / "d.md.tmp")
    assert not is_candidate(tmp_path / ".hidden.md")
    assert not is_candidate(tmp_path / "~backup.md")


def test_iter_input_files_is_recursive_and_sorted(lab_root: Path) -> None:
    """The scan is recursive and sorted; temporary files are excluded."""
    write_input(lab_root, "b.md")
    write_input(lab_root, "a.txt")
    write_input(lab_root, "sub/c.md")
    write_input(lab_root, "skip.pdf")
    write_input(lab_root, "half.md.part")

    root = lab_root / "workspace" / "input"
    found = [path.relative_to(root).as_posix() for path in iter_input_files(root)]
    assert found == ["a.txt", "b.md", "sub/c.md"]
    assert iter_skipped_files(root) == ["half.md.part"]


# --- file stability ---


def test_stability_requires_unchanged_window(lab_root: Path) -> None:
    """A file is stable only after a window of unchanged `(size, mtime)`."""
    write_input(lab_root, "note.md", "v1")
    settings = _settings(lab_root, stability=5.0)
    detector = Detector(settings)

    first = detector.scan(now=100.0)
    assert first.batch is None
    assert [item.relative_path for item in first.unstable] == ["note.md"]

    still = detector.scan(now=103.0)
    assert still.batch is None
    assert [item.relative_path for item in still.unstable] == ["note.md"]

    ready = detector.scan(now=105.0)
    assert ready.batch is not None
    assert ready.batch.files == ("note.md",)


def test_stability_window_restarts_on_modification(lab_root: Path) -> None:
    """Modifying a file restarts the stability window."""
    target = write_input(lab_root, "note.md", "v1")
    settings = _settings(lab_root, stability=5.0)
    detector = Detector(settings)

    detector.scan(now=100.0)
    # The file changed between scans — the window starts over.
    target.write_text("v2-changed", encoding="utf-8")
    assert detector.scan(now=105.0).batch is None
    assert detector.scan(now=109.0).batch is None
    assert detector.scan(now=110.0).batch is not None


def test_stability_tracker_forgets_vanished_files() -> None:
    """A vanished file is forgotten and does not disturb new observations."""
    tracker = StabilityTracker()
    item = fingerprint_of("x.md", size=3, mtime=1.0)
    tracker.observe([item], now=0.0, stability_seconds=5.0)
    tracker.observe([], now=1.0, stability_seconds=5.0)
    # After being forgotten, the file is observed for the first time again — unstable again.
    stable, unstable = tracker.observe([item], now=2.0, stability_seconds=5.0)
    assert stable == ()
    assert unstable == (item,)


def fingerprint_of(name: str, *, size: int, mtime: float) -> FileFingerprint:
    """A helper fingerprint with no file on disk."""
    return FileFingerprint(relative_path=name, size=size, mtime=mtime)


def test_zero_stability_marks_file_stable_immediately(lab_root: Path) -> None:
    """With `TEMPORAL_STABILITY_SECONDS=0`, a file is ready for ingest at once."""
    write_input(lab_root, "note.md")
    settings = _settings(lab_root, stability=0.0)
    outcome = detect_once(settings)
    assert outcome.batch is not None
    assert outcome.batch.files == ("note.md",)
    assert outcome.batch.folder == "input"


# --- deterministic batch_id ---


def test_batch_id_is_order_independent_and_stable() -> None:
    """`batch_id` is a path-set hash: order-independent and stable."""
    first = batch_id_for(["a.md", "b/c.md"])
    second = batch_id_for(["b/c.md", "a.md"])
    other = batch_id_for(["a.md", "b/d.md"])
    assert first == second
    assert first != other
    assert len(first) == 16


def test_batch_id_changes_when_set_changes(lab_root: Path) -> None:
    """A new file yields a new `batch_id` (a separate ingest run)."""
    write_input(lab_root, "a.md")
    settings = _settings(lab_root, stability=0.0)
    first = detect_once(settings).batch
    assert first is not None
    write_input(lab_root, "b.md")
    second = detect_once(settings).batch
    assert second is not None
    assert second.batch_id != first.batch_id
    assert second.files == ("a.md", "b.md")


# --- deduplication by durable key ---


def test_pending_skips_batch_with_durable_key(lab_root: Path, tmp_path: Path) -> None:
    """The detector skips a batch whose `ingest:<batch_id>` key already exists."""
    write_input(lab_root, "note.md")
    settings = _settings(lab_root, stability=0.0)
    store = StateStore(tmp_path / "state.sqlite")
    detector = Detector(settings, store=store)

    batch = detector.pending()
    assert batch is not None
    assert detector.is_processed(batch.batch_id) is False

    # The Activity sets the key, not the detector.
    assert store.mark_operation(STATE_TASK_ID, ingest_batch_key(batch.batch_id)) is True
    assert detector.is_processed(batch.batch_id) is True
    assert detector.pending() is None
    store.close()


def test_mark_submitted_prevents_duplicate_launch(lab_root: Path) -> None:
    """A submitted batch is not handed out again in the same process."""
    write_input(lab_root, "note.md")
    settings = _settings(lab_root, stability=0.0)
    detector = Detector(settings)
    batch = detector.pending()
    assert batch is not None
    detector.mark_submitted(batch)
    assert detector.pending() is None


# --- rescan-on-restart ---


def test_rescan_on_restart_without_key(lab_root: Path, tmp_path: Path) -> None:
    """After a restart (a new detector), an unprocessed file shows up again."""
    write_input(lab_root, "note.md")
    settings = _settings(lab_root, stability=0.0)
    db = tmp_path / "state.sqlite"

    first_store = StateStore(db)
    first = Detector(settings, store=first_store).pending()
    assert first is not None
    first_store.close()

    # No key — a new process finds the file again (nothing is lost).
    second_store = StateStore(db)
    restarted = Detector(settings, store=second_store).pending()
    assert restarted is not None
    assert restarted.batch_id == first.batch_id
    second_store.close()


def test_rescan_on_restart_with_key_is_skipped(lab_root: Path, tmp_path: Path) -> None:
    """After a restart, a processed file (key present) is not started again."""
    write_input(lab_root, "note.md")
    settings = _settings(lab_root, stability=0.0)
    db = tmp_path / "state.sqlite"

    store = StateStore(db)
    batch = Detector(settings, store=store).pending()
    assert batch is not None
    store.mark_operation(STATE_TASK_ID, ingest_batch_key(batch.batch_id))
    store.close()

    reopened = StateStore(db)
    assert Detector(settings, store=reopened).pending() is None
    reopened.close()


# --- CLI core ---


def test_detect_once_reports_skipped_and_batch(lab_root: Path) -> None:
    """`detect_once` returns both the batch and the list of skipped files."""
    write_input(lab_root, "ready.md")
    write_input(lab_root, "half.md.part")
    settings = _settings(lab_root, stability=0.0)
    outcome = detect_once(settings)
    assert outcome.batch is not None
    assert outcome.batch.files == ("ready.md",)
    assert outcome.skipped == ("half.md.part",)
