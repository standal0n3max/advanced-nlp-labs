"""CLI Lab 04 (прогоны 1–3) — детектор, Temporal (Task 1) и Schedule/отчёты (Task 2).

Команды:

- `detect-once` — один проход детектора: скан `workspace/input/`, проверка
  стабильности, сборка batch и печать результата (для тестов/демо);
- `detect-watch` — цикл детектора: печатает новые батчи по мере появления
  стабильных файлов;
- `worker` — запуск Temporal Worker (Workflows + Activities) до отмены;
- `start-ingest --folder <папка>` — ручной запуск `IngestWorkflow` для демо/теста:
  собрать batch из готовых файлов папки, стартовать Workflow с дедупом
  (`USE_EXISTING` + `REJECT_DUPLICATE`) и дождаться сводки;
- `schedule-create [--interval <сек>]` — создать расписание отчётов по темам
  (Task 2), интервал — `TEMPORAL_REPORT_INTERVAL_SECONDS`;
- `schedule-list` — список расписаний (id, интервал, пауза);
- `schedule-trigger` — немедленный прогон расписания (демо/тест);
- `schedule-pause` — поставить расписание на паузу (сохраняя историю);
- `schedule-stop` — удалить расписание (ТЗ:516 «stop the Schedule»);
- `reports` — реестр отчётов `_reports/index.json` (история + `latest`);
- `reports-open <report_id>` — напечатать markdown-отчёт по `report_id`;
- `status` — сводка: реестр отчётов + состояние расписаний (если сервер доступен).

Каждый вызов CLI — новый процесс; durable-ключи лежат в SQLite
(`runtime/lab04-temporal/task_state.sqlite`) и переживают рестарт. Настройки берутся
через `settings_for_lab("lab04-temporal")` (изоляция путей — грабля Lab 02: иначе
пути уедут в Lab 01).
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


async def run_detect_watch(
    settings: TemporalSettings,
    *,
    interval: float | None,
    max_batches: int | None = None,
    max_scans: int | None = None,
) -> list[dict[str, Any]]:
    """Цикл детектора: на каждый новый стабильный batch **сам** стартовать ингест.

    Это и есть «автоматический ингест» Task 1: детектор не просто печатает batch, а
    запускает `IngestWorkflow` (дедуп `USE_EXISTING`/`REJECT_DUPLICATE`), поэтому файлы
    попадают в корпус **без ручной команды** `start-ingest`. Возвращает список
    запущенных батчей (для тестов/демо).

    `max_batches` — выйти после N запущенных батчей; `max_scans` — выйти после N
    проходов скана (нужно тестам, чтобы ограничить ожидание, когда батчей нет).
    """
    store = _state_store(settings)
    detector = Detector(settings, store=store)
    pause = settings.ingest_interval_seconds if interval is None else interval
    print(f"Наблюдение за {settings.input_dir} (интервал {pause}с, Ctrl+C для выхода)", flush=True)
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
    """Цикл детектора: запускать ингест новых батчей до Ctrl+C."""
    try:
        asyncio.run(run_detect_watch(settings, interval=interval))
    except KeyboardInterrupt:
        return 130
    return 0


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


# --- Task 2 (M3): Schedule и отчёты по темам ---


@beartype
def cmd_schedule_create(settings: TemporalSettings, *, interval: float | None) -> int:
    """Создать расписание отчётов (`TEMPORAL_SCHEDULE_ID`) с заданным интервалом."""
    payload = asyncio.run(_schedule_create(settings, interval=interval))
    print(_dump(payload))
    return 0


async def _schedule_create(
    settings: TemporalSettings, *, interval: float | None
) -> dict[str, Any]:
    """Создать расписание и вернуть его описание (id, интервал, пауза)."""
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
    """Печать списка расписаний (id, интервал, пауза)."""
    payload = asyncio.run(_schedule_list(settings))
    print(_dump(payload))
    return 0


async def _schedule_list(settings: TemporalSettings) -> list[dict[str, Any]]:
    """Список расписаний (вынесено из синхронной обёртки)."""
    return await list_schedules(await connect_temporal(settings))


@beartype
def cmd_schedule_trigger(settings: TemporalSettings) -> int:
    """Немедленно запустить один прогон расписания (демо/тест)."""
    asyncio.run(_schedule_trigger(settings))
    print(_dump({"schedule_id": settings.schedule_id, "action": "triggered"}))
    return 0


async def _schedule_trigger(settings: TemporalSettings) -> None:
    """Триггер расписания (вынесено, чтобы не мешать синхронной обёртке)."""
    await trigger_schedule(await connect_temporal(settings), settings)


@beartype
def cmd_schedule_pause(settings: TemporalSettings, *, note: str = "paused by CLI") -> int:
    """Поставить расписание на паузу (запуски прекращаются, история сохраняется)."""
    asyncio.run(_schedule_pause(settings, note=note))
    print(_dump({"schedule_id": settings.schedule_id, "action": "paused", "note": note}))
    return 0


async def _schedule_pause(settings: TemporalSettings, *, note: str) -> None:
    """Пауза расписания (вынесено из синхронной обёртки)."""
    await pause_schedule(await connect_temporal(settings), settings, note=note)


@beartype
def cmd_schedule_stop(settings: TemporalSettings) -> int:
    """Удалить расписание (ТЗ:516 «stop the Schedule»)."""
    asyncio.run(_schedule_stop(settings))
    print(_dump({"schedule_id": settings.schedule_id, "action": "stopped"}))
    return 0


async def _schedule_stop(settings: TemporalSettings) -> None:
    """Удаление расписания (вынесено из синхронной обёртки)."""
    await stop_schedule(await connect_temporal(settings), settings)


@beartype
def cmd_reports(settings: TemporalSettings) -> int:
    """Печать реестра отчётов `_reports/index.json` (история + `latest`)."""
    print(_dump(reports_list(settings)))
    return 0


@beartype
def cmd_reports_open(settings: TemporalSettings, *, report_id: str) -> int:
    """Напечатать markdown-отчёт по `report_id` (код 1, если отчёт не найден)."""
    markdown = reports_open(settings, report_id)
    if markdown is None:
        print(_dump({"report_id": report_id, "action": "not found"}))
        return 1
    print(markdown)
    return 0


@beartype
def cmd_status(settings: TemporalSettings) -> int:
    """Сводка лабы: реестр отчётов и состояние расписаний (если сервер доступен)."""
    payload: dict[str, Any] = {
        "schedule_id": settings.schedule_id,
        "index_reports": settings.index_reports,
        "reports": reports_list(settings),
    }
    try:
        payload["schedules"] = asyncio.run(_schedule_list(settings))
    except Exception as exc:  # noqa: BLE001 - CLI-статус не должен падать без сервера
        payload["schedules"] = None
        payload["schedules_error"] = str(exc)
    print(_dump(payload))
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

    sched_create = sub.add_parser(
        "schedule-create", help="Создать расписание отчётов по темам (Task 2)"
    )
    sched_create.add_argument(
        "--interval",
        type=float,
        default=None,
        help="Интервал расписания в секундах (по умолчанию TEMPORAL_REPORT_INTERVAL_SECONDS)",
    )

    sub.add_parser("schedule-list", help="Список расписаний (id, интервал, пауза)")
    sub.add_parser("schedule-trigger", help="Немедленный прогон расписания (демо)")
    sub.add_parser("schedule-pause", help="Поставить расписание на паузу")
    sub.add_parser("schedule-stop", help="Удалить расписание (stop the Schedule)")

    sub.add_parser("reports", help="Реестр отчётов (_reports/index.json)")

    reports_open = sub.add_parser("reports-open", help="Напечатать отчёт по report_id")
    reports_open.add_argument("report_id", type=str, help="report_id из реестра отчётов")

    sub.add_parser("status", help="Сводка лабы: отчёты и состояние расписаний")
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
