"""M3 — Temporal Schedule для периодических отчётов (Task 2).

Schedule запускает `TopicReportWorkflow` по интервалу `TEMPORAL_REPORT_INTERVAL_SECONDS`
и управляется из CLI (`schedule-create`/`schedule-list`/`schedule-trigger`/
`schedule-pause`/`schedule-stop`):

- **create** — `client.create_schedule(TEMPORAL_SCHEDULE_ID, Schedule(...))`
  **позиционно** (`id` первым аргументом, не `id=`): интервал — `ScheduleSpec(
  intervals=[ScheduleIntervalSpec(every=...)])`, политика перекрытия —
  `SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP)` (при длинном анализе и коротком
  интервале прогоны не накапливаются);
- **pause** — `ScheduleHandle.pause(note=...)` (останавливает запуски, сохраняя
  расписание и историю);
- **stop** — `ScheduleHandle.delete()` (прямое требование ТЗ:516 «create/stop the
  Schedule»);
- **trigger** — `ScheduleHandle.trigger()` (немедленный прогон для демо).

Период отчёта формируется при срабатывании: аргумент Workflow пуст, поэтому период
берёт детерминированный `workflow.now()` внутри Workflow (не `datetime.now()`).
Повторный запуск за тот же период безопасен: `analyze_activity`/`publish_report_activity`
идемпотентны по `report_id = sha1(period)` и durable-ключу `report:<period>`, а
`ScheduleActionStartWorkflow(id=...)` Temporal дополняет временной меткой срабатывания,
поэтому каждый запуск получает уникальный Workflow ID (иначе повторный триггер упёрся бы
в уже занятый ID).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, cast

from beartype import beartype
from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleHandle,
    ScheduleIntervalSpec,
    ScheduleListDescription,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleSpec,
)
from temporalio.common import RetryPolicy

from anlp_temporal.config import TemporalSettings, temporal_settings
from anlp_temporal.contracts import ActivityPolicy, ReportRequest
from anlp_temporal.workflows import TopicReportWorkflow

# Конечное число попыток Activity отчёта по умолчанию в расписании.
DEFAULT_SCHEDULE_ATTEMPTS = 3


@beartype
def build_schedule(
    settings: TemporalSettings,
    *,
    interval_seconds: float | None = None,
    policy_attempts: int = DEFAULT_SCHEDULE_ATTEMPTS,
) -> Schedule:
    """Собрать `Schedule` для `TopicReportWorkflow`: интервал + overlap=SKIP.

    Аргумент Workflow — `ReportRequest` с пустым периодом: реальный период берёт
    Workflow из `workflow.now()` при срабатывании (детерминированно). Политика ретраев
    Activity — та же, что у остальных задач лабы. `id` задаём как префикс: Temporal
    дополняет его временной меткой срабатывания, поэтому каждый запуск уникален и
    повторный `trigger` не конфликтует по Workflow ID.
    """
    every = interval_seconds if interval_seconds is not None else settings.report_interval_seconds
    policy = ActivityPolicy(
        maximum_attempts=policy_attempts,
        heartbeat_seconds=settings.heartbeat_seconds,
    )
    action = ScheduleActionStartWorkflow(
        TopicReportWorkflow.run,
        ReportRequest(period="", policy=policy),
        id=f"{settings.schedule_id}-run",
        task_queue=settings.task_queue,
        retry_policy=RetryPolicy(maximum_attempts=policy_attempts),
    )
    spec = ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(seconds=every))])
    overlap = SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP)
    return Schedule(action=action, spec=spec, policy=overlap)


@beartype
async def create_schedule(
    client: Client,
    settings: TemporalSettings | None = None,
    *,
    interval_seconds: float | None = None,
) -> ScheduleHandle:
    """Создать расписание отчётов (id из настроек). `id` передаётся **позиционно**."""
    cfg = settings if settings is not None else temporal_settings()
    schedule = build_schedule(cfg, interval_seconds=interval_seconds)
    return await client.create_schedule(cfg.schedule_id, schedule)


@beartype
async def list_schedules(client: Client) -> list[dict[str, Any]]:
    """Список расписаний: id, интервал и признак паузы (для CLI `schedule-list`).

    Аннотация `Client.list_schedules` в SDK неточна (помечена как возвращающая
    `ScheduleAsyncIterator`, хотя это `async def`) — приводим к `Any` и итерируем.
    `schedule` в описании может быть `None` (raw-форма), поэтому проверяем.
    """
    result: list[dict[str, Any]] = []
    iterator = await cast("Any", client.list_schedules())
    async for description in iterator:
        item: ScheduleListDescription = description
        listed = item.schedule
        intervals = (
            [interval.every.total_seconds() for interval in listed.spec.intervals]
            if listed is not None
            else []
        )
        result.append(
            {
                "id": item.id,
                "paused": listed.state.paused if listed is not None else False,
                "note": listed.state.note if listed is not None else None,
                "interval_seconds": intervals,
            }
        )
    return result


@beartype
def schedule_handle(client: Client, settings: TemporalSettings | None = None) -> ScheduleHandle:
    """Хэндл расписания по id из настроек (без обращения к серверу)."""
    cfg = settings if settings is not None else temporal_settings()
    return client.get_schedule_handle(cfg.schedule_id)


@beartype
async def trigger_schedule(
    client: Client, settings: TemporalSettings | None = None
) -> None:
    """Немедленно запустить один прогон расписания (демо/тест)."""
    await schedule_handle(client, settings).trigger()


@beartype
async def pause_schedule(
    client: Client, settings: TemporalSettings | None = None, *, note: str = "paused by CLI"
) -> None:
    """Поставить расписание на паузу (запуски прекращаются, расписание сохраняется)."""
    await schedule_handle(client, settings).pause(note=note)


@beartype
async def stop_schedule(client: Client, settings: TemporalSettings | None = None) -> None:
    """Удалить расписание (ТЗ:516 «stop the Schedule»)."""
    await schedule_handle(client, settings).delete()


__all__ = [
    "DEFAULT_SCHEDULE_ATTEMPTS",
    "build_schedule",
    "create_schedule",
    "list_schedules",
    "pause_schedule",
    "schedule_handle",
    "stop_schedule",
    "trigger_schedule",
]
