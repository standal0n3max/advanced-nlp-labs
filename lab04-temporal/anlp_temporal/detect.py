"""M1 — детектор новых файлов: периодический скан, стабильность, дедуп по ключу.

Детерминированное ядро Task 1 (авто-ингест) **вне** Temporal. Детектор:

1. периодически сканирует `workspace/input/` рекурсивно (только `.md`/`.txt`);
2. проверяет **стабильность** файла — размер и mtime неизменны в течение
   `TEMPORAL_STABILITY_SECONDS` (файлы с временными именами `.tmp`/`.part`/`~`
   пропускаются — эвристика temp-rename);
3. собирает batch из новых стабильных файлов и считает **детерминированный**
   `batch_id` (хэш набора относительных путей);
4. **читает** durable-ключ `StateStore.has_operation("ingest:<batch_id>")` и
   пропускает уже обработанное. **Сам ключ детектор не ставит** — его ставит
   Activity после успешной записи L0/L1/L2 (иначе падение Workflow потеряло бы
   файл, ТЗ:523 «No lost files»).

**Rescan-on-restart:** ключ хранится в SQLite (`StateStore`), а не в памяти, поэтому
после падения детектор снова видит необработанные файлы (ключа ещё нет) и запускает
ингест заново. Ядро (`scan`/`pending`) тестируется без Temporal.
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

# Расширения, которые считаются документами корпуса (как в Lab 03).
INPUT_SUFFIXES: tuple[str, ...] = (".md", ".txt")

# Признаки незавершённой записи файла (temp-rename): пропускаем.
TEMP_SUFFIXES: tuple[str, ...] = (".tmp", ".part", ".crdownload", ".swp", ".filepart")

# Идентификатор задачи в StateStore: один на лабу (ключи уникальны внутри неё).
# Детектор читает ключ, Activity M2 ставит его с тем же task_id.
STATE_TASK_ID = "lab04-temporal"


@dataclass(frozen=True)
class FileFingerprint:
    """Снимок файла: относительный путь, размер и mtime."""

    relative_path: str
    size: int
    mtime: float


@dataclass(frozen=True)
class DetectedBatch:
    """Готовый к ингесту batch: детерминированный id и список файлов."""

    batch_id: str
    folder: str
    files: tuple[str, ...]

    @property
    def count(self) -> int:
        """Число файлов в batch."""
        return len(self.files)


@dataclass(frozen=True)
class ScanOutcome:
    """Результат одного скана: batch (если есть) + стабильные/нестабильные/пропущенные."""

    batch: DetectedBatch | None
    stable: tuple[FileFingerprint, ...]
    unstable: tuple[FileFingerprint, ...]
    skipped: tuple[str, ...]


@beartype
def is_candidate(path: Path) -> bool:
    """Является ли файл документом корпуса (расширение и не временное имя)."""
    suffix = path.suffix.lower()
    if suffix not in INPUT_SUFFIXES:
        return False
    name = path.name
    if name.startswith(".") or name.startswith("~"):
        return False
    return suffix not in TEMP_SUFFIXES


@beartype
def iter_input_files(input_dir: Path) -> list[Path]:
    """Рекурсивно собрать файлы-документы в папке входа (отсортированные)."""
    if not input_dir.exists():
        return []
    return sorted(path for path in input_dir.rglob("*") if path.is_file() and is_candidate(path))


@beartype
def iter_skipped_files(input_dir: Path) -> list[str]:
    """Относительные пути файлов, пропущенных как незавершённые (temp-rename)."""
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
    """Снять отпечаток файла относительно корня входа."""
    stat = path.stat()
    return FileFingerprint(
        relative_path=path.relative_to(root).as_posix(),
        size=stat.st_size,
        mtime=stat.st_mtime,
    )


@beartype
def batch_id_for(relative_paths: Iterable[str]) -> str:
    """Детерминированный `batch_id` — SHA-1 от отсортированного набора путей."""
    digest = hashlib.sha1()
    for relative in sorted(relative_paths):
        digest.update(relative.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()[:16]


class StabilityTracker:
    """Отслеживает неизменность `(size, mtime)` файлов между сканами.

    Файл считается стабильным, если его отпечаток не менялся в течение
    `stability_seconds`. Смена размера/mtime перезапускает окно. Исчезнувшие файлы
    забываются. Состояние — в памяти процесса; детектор переживает рестарт за счёт
    повторного скана (rescan-on-restart).
    """

    def __init__(self) -> None:
        # relative_path -> (size, mtime, время первого наблюдения отпечатка)
        self._first_seen: dict[str, tuple[int, float, float]] = {}

    @beartype
    def observe(
        self,
        fingerprints: Iterable[FileFingerprint],
        *,
        now: float,
        stability_seconds: float,
    ) -> tuple[tuple[FileFingerprint, ...], tuple[FileFingerprint, ...]]:
        """Разделить отпечатки на стабильные и нестабильные, обновив состояние.

        Файл стабилен, если отпечаток `(size, mtime)` не менялся дольше
        `stability_seconds`. Первое наблюдение или изменение перезапускает окно.
        При `stability_seconds == 0` файл стабилен сразу.
        """
        stable: list[FileFingerprint] = []
        unstable: list[FileFingerprint] = []
        seen: set[str] = set()
        for item in fingerprints:
            seen.add(item.relative_path)
            previous = self._first_seen.get(item.relative_path)
            if previous is None or (previous[0], previous[1]) != (item.size, item.mtime):
                # Первое наблюдение или файл изменился — окно начинается сейчас.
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
        """Забыть наблюдения (например, перед чистым прогоном)."""
        self._first_seen.clear()


@beartype
def folder_for(settings: TemporalSettings) -> str:
    """Папка входа относительно корня workspace (то, что ждёт `run_ingestion`)."""
    return settings.input_dir.relative_to(settings.workspace_root).as_posix()


class Detector:
    """Детектор новых файлов: скан, стабильность, чтение durable-ключа.

    `store` — необязательный `StateStore` (Lab 02). Если задан, `pending` пропускает
    батчи, для которых уже стоит ключ `ingest:<batch_id>`. `_submitted` помнит
    батчи, отправленные этим процессом (дедуп «в полёте»); после рестарта память
    пуста — детектор снова видит файл, если ключ ещё не поставлен.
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
        """Один скан: отпечатки, стабильность, сборка batch."""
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
        """Стоит ли durable-ключ `ingest:<batch_id>` (читает детектор, ставит Activity)."""
        if self.store is None:
            return False
        return self.store.has_operation(self.task_id, ingest_batch_key(batch_id))

    @beartype
    def pending(self, *, now: float | None = None) -> DetectedBatch | None:
        """Batch, который нужно запустить: есть файлы, нет ключа и он не отправлен."""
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
        """Запомнить, что batch отправлен на ингест (дедуп «в полёте»)."""
        self._submitted.add(batch.batch_id)


@beartype
def detect_once(
    settings: TemporalSettings | None = None,
    *,
    store: StateStore | None = None,
    now: float | None = None,
) -> ScanOutcome:
    """Один проход детектора (для CLI `detect-once` и тестов)."""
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
    """Бесконечный генератор новых батчей (основа `detect-watch`).

    Каждую итерацию делает скан, отдаёт pending-batch и помечает его отправленным.
    Ожидание между сканами — `interval` (по умолчанию `TEMPORAL_INGEST_INTERVAL_SECONDS`).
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
