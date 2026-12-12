"""CLI Lab 04 (прогоны 1–2) — детектор файлов и Temporal (Task 1).

Команды:

- `detect-once` — один проход детектора: скан `workspace/input/`, проверка
  стабильности, сборка batch и печать результата (для тестов/демо);
- `detect-watch` — цикл детектора: печатает новые батчи по мере появления
  стабильных файлов;
- `worker` — запуск Temporal Worker (Workflows + Activities) до отмены;
- `start-ingest --folder <папка>` — ручной запуск `IngestWorkflow` для демо/теста:
  собрать batch из готовых файлов папки, стартовать Workflow с дедупом
  (`USE_EXISTING` + `REJECT_DUPLICATE`) и дождаться сводки.

Команды Schedule/отчётов (`schedule-*`, `reports`) появятся в M3. Каждый вызов CLI —
новый процесс; durable-ключи лежат в SQLite (`runtime/lab04-temporal/task_state.sqlite`)
и переживают рестарт.

Настройки берутся через `settings_for_lab("lab04-temporal")` (изоляция путей —
грабля Lab 02: иначе пути уедут в Lab 01).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from collections.abc import Sequence
from typing import Any

from beartype import beartype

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
from anlp_temporal.worker import run_worker


@beartype
def _dump(value: Any) -> str:
    """Сериализовать значение в читаемый JSON."""
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


@beartype
def _state_store(settings: TemporalSettings) -> StateStore:
    """Открыть общий StateStore лабы (durable-ключи ингеста)."""
    settings.base.runtime_dir.mkdir(parents=True, exist_ok=True)
    return StateStore(settings.base.runtime_dir / "task_state.sqlite")


@beartype
def outcome_payload(outcome: ScanOutcome) -> dict[str, Any]:
    """Преобразовать результат скана в JSON-совместимый словарь."""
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
    """Один проход детектора: печать стабильных/нестабильных файлов и batch."""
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


@beartype
def cmd_detect_watch(settings: TemporalSettings, *, interval: float | None) -> int:
    """Цикл детектора: печатать новые батчи по мере появления стабильных файлов."""
    store = _state_store(settings)
    detector = Detector(settings, store=store)
    pause = settings.ingest_interval_seconds if interval is None else interval
    print(f"Наблюдение за {settings.input_dir} (интервал {pause}с, Ctrl+C для выхода)")
    try:
        while True:
            batch = detector.pending()
            if batch is not None:
                detector.mark_submitted(batch)
                print(_dump({"batch_id": batch.batch_id, "folder": batch.folder, "files": list(batch.files)}))
            time.sleep(pause)
    except KeyboardInterrupt:
        return 130
    finally:
        store.close()


@beartype
def normalize_folder(settings: TemporalSettings, folder: str) -> str:
    """Нормализовать папку входа: принять и `input`, и `workspace/input`.

    `run_ingestion`/`safe_path` ждут путь **относительно корня workspace**, а в
    документации/гейтах встречается форма `workspace/input`. Срезаем ведущее имя
    корня, чтобы работали обе формы.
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
    """Собрать batch готовых файлов папки: `(batch_id, относительные имена)` или `None`."""
    resolved = safe_path(settings.workspace_root, normalize_folder(settings, folder), must_exist=True)
    files = iter_input_files(resolved)
    if not files:
        return None
    names = tuple(sorted(relative_to_root(resolved, path) for path in files))
    return batch_id_for(names), names


@beartype
async def run_ingest_for_folder(settings: TemporalSettings, *, folder: str) -> dict[str, Any]:
    """Ядро `start-ingest`: собрать batch, проверить ключ, стартовать Workflow, дождаться.

    Возвращает payload для печати (включая признак пропуска по durable-ключу).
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
    """Ручной запуск `IngestWorkflow` для папки (демо/тест): дедуп + ожидание сводки."""
    payload = asyncio.run(run_ingest_for_folder(settings, folder=folder))
    print(_dump(payload))
    return 1 if payload["action"] == "nothing to ingest" else 0


@beartype
def cmd_worker(settings: TemporalSettings) -> int:
    """Запустить Temporal Worker до отмены (Ctrl+C)."""
    try:
        asyncio.run(run_worker(settings))
    except KeyboardInterrupt:
        return 130
    return 0


@beartype
def build_parser() -> argparse.ArgumentParser:
    """Собрать парсер аргументов CLI."""
    parser = argparse.ArgumentParser(
        prog="anlp-temporal", description="Lab 04 — Temporal: авто-ингест и отчёты по темам"
    )
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("detect-once", help="Один проход детектора новых файлов")

    watch = sub.add_parser("detect-watch", help="Цикл детектора новых файлов")
    watch.add_argument(
        "--interval", type=float, default=None, help="Пауза между сканами, секунды"
    )

    sub.add_parser("worker", help="Запустить Temporal Worker (Workflows + Activities)")

    start = sub.add_parser("start-ingest", help="Ручной запуск IngestWorkflow для папки")
    start.add_argument(
        "--folder",
        type=str,
        required=True,
        help="Папка новых файлов (напр. input или workspace/input)",
    )
    return parser


@beartype
def main(argv: Sequence[str] | None = None) -> int:
    """Точка входа CLI. Вернуть код выхода."""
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
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
