"""M1: детерминированное ядро детектора — стабильность, дедуп, rescan-on-restart.

Ядро тестируется **без** Temporal: только файловая система и `StateStore`.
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
    """Настройки Lab 04 с заданным окном стабильности (для управления временем)."""
    return temporal_settings(
        base=Settings(ANLP_LAB_ROOT=lab_root),
        env=TemporalEnv(TEMPORAL_STABILITY_SECONDS=stability),
    )


# --- фильтрация файлов ---


def test_is_candidate_filters_suffix_and_temp_names(tmp_path: Path) -> None:
    """Кандидаты — только `.md`/`.txt` без временных имён."""
    assert is_candidate(tmp_path / "a.md")
    assert is_candidate(tmp_path / "b.txt")
    assert not is_candidate(tmp_path / "c.pdf")
    assert not is_candidate(tmp_path / "d.md.tmp")
    assert not is_candidate(tmp_path / ".hidden.md")
    assert not is_candidate(tmp_path / "~backup.md")


def test_iter_input_files_is_recursive_and_sorted(lab_root: Path) -> None:
    """Скан рекурсивен и отсортирован; временные файлы не попадают."""
    write_input(lab_root, "b.md")
    write_input(lab_root, "a.txt")
    write_input(lab_root, "sub/c.md")
    write_input(lab_root, "skip.pdf")
    write_input(lab_root, "half.md.part")

    root = lab_root / "workspace" / "input"
    found = [path.relative_to(root).as_posix() for path in iter_input_files(root)]
    assert found == ["a.txt", "b.md", "sub/c.md"]
    assert iter_skipped_files(root) == ["half.md.part"]


# --- стабильность файла ---


def test_stability_requires_unchanged_window(lab_root: Path) -> None:
    """Файл стабилен только после окна неизменности `(size, mtime)`."""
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
    """Изменение файла перезапускает окно стабильности."""
    target = write_input(lab_root, "note.md", "v1")
    settings = _settings(lab_root, stability=5.0)
    detector = Detector(settings)

    detector.scan(now=100.0)
    # Файл изменился между сканами — окно начинается заново.
    target.write_text("v2-changed", encoding="utf-8")
    assert detector.scan(now=105.0).batch is None
    assert detector.scan(now=109.0).batch is None
    assert detector.scan(now=110.0).batch is not None


def test_stability_tracker_forgets_vanished_files() -> None:
    """Исчезнувший файл забывается и не мешает новым наблюдениям."""
    tracker = StabilityTracker()
    item = fingerprint_of("x.md", size=3, mtime=1.0)
    tracker.observe([item], now=0.0, stability_seconds=5.0)
    tracker.observe([], now=1.0, stability_seconds=5.0)
    # После «забвения» файл снова первый раз наблюдается — снова нестабилен.
    stable, unstable = tracker.observe([item], now=2.0, stability_seconds=5.0)
    assert stable == ()
    assert unstable == (item,)


def fingerprint_of(name: str, *, size: int, mtime: float) -> FileFingerprint:
    """Вспомогательный отпечаток без файла на диске."""
    return FileFingerprint(relative_path=name, size=size, mtime=mtime)


def test_zero_stability_marks_file_stable_immediately(lab_root: Path) -> None:
    """При `TEMPORAL_STABILITY_SECONDS=0` файл готов к ингесту сразу."""
    write_input(lab_root, "note.md")
    settings = _settings(lab_root, stability=0.0)
    outcome = detect_once(settings)
    assert outcome.batch is not None
    assert outcome.batch.files == ("note.md",)
    assert outcome.batch.folder == "input"


# --- детерминированный batch_id ---


def test_batch_id_is_order_independent_and_stable() -> None:
    """`batch_id` — хэш набора путей: не зависит от порядка и стабилен."""
    first = batch_id_for(["a.md", "b/c.md"])
    second = batch_id_for(["b/c.md", "a.md"])
    other = batch_id_for(["a.md", "b/d.md"])
    assert first == second
    assert first != other
    assert len(first) == 16


def test_batch_id_changes_when_set_changes(lab_root: Path) -> None:
    """Новый файл даёт новый `batch_id` (отдельный запуск ингеста)."""
    write_input(lab_root, "a.md")
    settings = _settings(lab_root, stability=0.0)
    first = detect_once(settings).batch
    assert first is not None
    write_input(lab_root, "b.md")
    second = detect_once(settings).batch
    assert second is not None
    assert second.batch_id != first.batch_id
    assert second.files == ("a.md", "b.md")


# --- дедуп по durable-ключу ---


def test_pending_skips_batch_with_durable_key(lab_root: Path, tmp_path: Path) -> None:
    """Детектор пропускает batch, для которого уже стоит `ingest:<batch_id>`."""
    write_input(lab_root, "note.md")
    settings = _settings(lab_root, stability=0.0)
    store = StateStore(tmp_path / "state.sqlite")
    detector = Detector(settings, store=store)

    batch = detector.pending()
    assert batch is not None
    assert detector.is_processed(batch.batch_id) is False

    # Ключ ставит Activity (M2), а не детектор.
    assert store.mark_operation(STATE_TASK_ID, ingest_batch_key(batch.batch_id)) is True
    assert detector.is_processed(batch.batch_id) is True
    assert detector.pending() is None
    store.close()


def test_mark_submitted_prevents_duplicate_launch(lab_root: Path) -> None:
    """Отправленный batch не отдаётся повторно в том же процессе."""
    write_input(lab_root, "note.md")
    settings = _settings(lab_root, stability=0.0)
    detector = Detector(settings)
    batch = detector.pending()
    assert batch is not None
    detector.mark_submitted(batch)
    assert detector.pending() is None


# --- rescan-on-restart ---


def test_rescan_on_restart_without_key(lab_root: Path, tmp_path: Path) -> None:
    """После рестарта (новый детектор) необработанный файл виден снова."""
    write_input(lab_root, "note.md")
    settings = _settings(lab_root, stability=0.0)
    db = tmp_path / "state.sqlite"

    first_store = StateStore(db)
    first = Detector(settings, store=first_store).pending()
    assert first is not None
    first_store.close()

    # Ключа нет — новый процесс снова находит файл (никаких потерь).
    second_store = StateStore(db)
    restarted = Detector(settings, store=second_store).pending()
    assert restarted is not None
    assert restarted.batch_id == first.batch_id
    second_store.close()


def test_rescan_on_restart_with_key_is_skipped(lab_root: Path, tmp_path: Path) -> None:
    """После рестарта обработанный файл (ключ есть) не запускается повторно."""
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


# --- CLI-ядро ---


def test_detect_once_reports_skipped_and_batch(lab_root: Path) -> None:
    """`detect_once` возвращает и batch, и список пропущенных файлов."""
    write_input(lab_root, "ready.md")
    write_input(lab_root, "half.md.part")
    settings = _settings(lab_root, stability=0.0)
    outcome = detect_once(settings)
    assert outcome.batch is not None
    assert outcome.batch.files == ("ready.md",)
    assert outcome.skipped == ("half.md.part",)
