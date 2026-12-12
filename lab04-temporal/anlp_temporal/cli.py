"""CLI Lab 04 (прогон 1: M0 + M1) — детектор новых файлов.

Команды этого прогона:

- `detect-once` — один проход детектора: скан `workspace/input/`, проверка
  стабильности, сборка batch и печать результата (для тестов/демо);
- `detect-watch` — цикл детектора: печатает новые батчи по мере появления
  стабильных файлов.

Команды Temporal (`worker`, `start-ingest`, `schedule-*`, `reports`) появятся в
M2/M3. Каждый вызов CLI — новый процесс; durable-ключи лежат в SQLite
(`runtime/lab04-temporal/task_state.sqlite`) и переживают рестарт.

Настройки берутся через `settings_for_lab("lab04-temporal")` (изоляция путей —
грабля Lab 02: иначе пути уедут в Lab 01).
"""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Sequence
from typing import Any

from beartype import beartype

from anlp_harness.state import StateStore
from anlp_temporal.config import TemporalSettings, temporal_settings
from anlp_temporal.detect import Detector, ScanOutcome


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
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
