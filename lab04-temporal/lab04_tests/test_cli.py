"""M1–M3: CLI-поверхность детектора, Temporal (Task 1) и Schedule/отчётов (Task 2)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from temporalio.testing import WorkflowEnvironment

from anlp_temporal.activities import IngestOutcome, set_ingest_runner
from anlp_temporal.cli import (
    build_parser,
    cmd_detect_once,
    cmd_reports,
    cmd_reports_open,
    cmd_start_ingest,
    cmd_status,
    ingest_batch,
    normalize_folder,
    outcome_payload,
    run_ingest_for_folder,
)
from anlp_temporal.client import connect_temporal
from anlp_temporal.config import TemporalSettings
from anlp_temporal.detect import Detector
from anlp_temporal.reports import publish_report
from anlp_temporal.worker import build_worker

from .conftest import write_input
from .test_reports import FakeReportES


def test_parser_has_detect_commands() -> None:
    """CLI содержит команды детектора, Temporal (Task 1) и Schedule/отчётов (Task 2)."""
    parser = build_parser()
    actions = [a for a in parser._actions if a.dest == "cmd"]  # noqa: SLF001 - проверка парсера
    choices = set(actions[0].choices or {})
    assert {
        "detect-once",
        "detect-watch",
        "worker",
        "start-ingest",
        "schedule-create",
        "schedule-list",
        "schedule-trigger",
        "schedule-pause",
        "schedule-stop",
        "reports",
        "reports-open",
        "status",
    } <= choices


def test_parser_accepts_watch_interval() -> None:
    """`detect-watch` принимает интервал в секундах."""
    parser = build_parser()
    args = parser.parse_args(["detect-watch", "--interval", "2.5"])
    assert args.cmd == "detect-watch"
    assert args.interval == 2.5


def test_parser_start_ingest_requires_folder() -> None:
    """`start-ingest` требует `--folder`."""
    parser = build_parser()
    args = parser.parse_args(["start-ingest", "--folder", "workspace/input"])
    assert args.cmd == "start-ingest"
    assert args.folder == "workspace/input"
    with pytest.raises(SystemExit):
        parser.parse_args(["start-ingest"])


def test_normalize_folder_strips_workspace_prefix(
    temporal_settings_fixture: TemporalSettings,
) -> None:
    """Папка входа принимается и как `input`, и как `workspace/input`."""
    assert normalize_folder(temporal_settings_fixture, "input") == "input"
    assert normalize_folder(temporal_settings_fixture, "workspace/input") == "input"
    assert normalize_folder(temporal_settings_fixture, "workspace") == "."


def test_ingest_batch_is_deterministic(
    lab_root: Path, temporal_settings_fixture: TemporalSettings
) -> None:
    """`ingest_batch` собирает готовые файлы и даёт детерминированный `batch_id`."""
    write_input(lab_root, "b.md", "# B")
    write_input(lab_root, "a.md", "# A")
    first = ingest_batch(temporal_settings_fixture, "workspace/input")
    second = ingest_batch(temporal_settings_fixture, "input")
    assert first is not None and second is not None
    assert first[0] == second[0]
    assert first[1] == ("a.md", "b.md")


def test_ingest_batch_empty_returns_none(
    lab_root: Path, temporal_settings_fixture: TemporalSettings
) -> None:
    """Пустая папка входа → нет batch."""
    assert ingest_batch(temporal_settings_fixture, "input") is None


def test_outcome_payload_shape(
    lab_root: Path, temporal_settings_fixture: TemporalSettings
) -> None:
    """`outcome_payload` отдаёт batch, стабильные/нестабильные и пропущенные файлы."""
    write_input(lab_root, "note.md")
    write_input(lab_root, "half.md.part")
    outcome = Detector(temporal_settings_fixture).scan()
    payload = outcome_payload(outcome)
    assert payload["batch"]["files"] == ["note.md"]
    assert payload["skipped"] == ["half.md.part"]
    assert payload["stable"] == ["note.md"]
    assert payload["unstable"] == []


def test_detect_once_cli_prints_batch(
    lab_root: Path,
    temporal_settings_fixture: TemporalSettings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`detect-once` печатает batch и действие (start ingest / skip)."""
    write_input(lab_root, "note.md")
    code = cmd_detect_once(temporal_settings_fixture)
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["batch"]["files"] == ["note.md"]
    assert payload["batch"]["folder"] == "input"
    assert payload["action"] == "start ingest"
    assert payload["already_processed"] is False


def test_start_ingest_cli_nothing_to_ingest(
    lab_root: Path,
    temporal_settings_fixture: TemporalSettings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`start-ingest` на пустой папке печатает `nothing to ingest` и код 1."""
    code = cmd_start_ingest(temporal_settings_fixture, folder="workspace/input")
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["action"] == "nothing to ingest"


def test_start_ingest_cli_skips_when_key_set(
    lab_root: Path,
    temporal_settings_fixture: TemporalSettings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Если durable-ключ уже стоит, `start-ingest` пропускает батч (без Temporal)."""
    from anlp_temporal.activities import open_state_store
    from anlp_temporal.contracts import ingest_batch_key
    from anlp_temporal.detect import STATE_TASK_ID

    write_input(lab_root, "note.md", "# Note")
    batch = ingest_batch(temporal_settings_fixture, "input")
    assert batch is not None
    store = open_state_store(temporal_settings_fixture)
    try:
        store.mark_operation(STATE_TASK_ID, ingest_batch_key(batch[0]))
    finally:
        store.close()
    code = cmd_start_ingest(temporal_settings_fixture, folder="workspace/input")
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["action"] == "skip (durable key set)"


async def test_start_ingest_cli_runs_workflow(
    temporal_env: WorkflowEnvironment,
    make_temporal_settings: Callable[..., TemporalSettings],
    lab_root: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`start-ingest` доводит батч до Workflow и печатает сводку (реальный dev-server)."""
    target = temporal_env.client.service_client.config.target_host
    settings = make_temporal_settings(
        TEMPORAL_ADDRESS=target, TEMPORAL_TASK_QUEUE="q-cli"
    )
    client = await connect_temporal(settings)
    write_input(lab_root, "note.md", "# Note\n\nbody")

    async def runner(cfg: TemporalSettings, folder: str, batch_id: str) -> IngestOutcome:
        return IngestOutcome(documents=1, fragments=2, status="completed")

    set_ingest_runner(runner)
    try:
        async with build_worker(client, settings, max_concurrent_activities=1):
            payload = await run_ingest_for_folder(settings, folder="workspace/input")
        assert payload["action"] == "ingest"
        assert payload["files"] == ["note.md"]
        assert payload["summary"]["documents"] == 1
        assert payload["workflow_id"].startswith("ingest-")
    finally:
        set_ingest_runner(None)


# --- M3: CLI отчётов и расписаний ---


def _publish_fixture_report(settings: TemporalSettings, *, period: str = "2026-12-13T02:00") -> str:
    """Опубликовать отчёт с fake ES-клиентом и вернуть его `report_id`."""
    fake = FakeReportES()
    ref = publish_report(
        settings,
        period=period,
        title="Темы корпуса",
        markdown="# Темы\n\nтело отчёта",
        corpus_hash="h",
        documents_covered=1,
        documents_total=2,
        status="partial",
        client=fake,
    )
    return ref.report_id


def test_parser_reports_open_requires_report_id() -> None:
    """`reports-open` требует позиционный `report_id`."""
    parser = build_parser()
    args = parser.parse_args(["reports-open", "abc123"])
    assert args.cmd == "reports-open"
    assert args.report_id == "abc123"
    with pytest.raises(SystemExit):
        parser.parse_args(["reports-open"])


def test_parser_schedule_create_accepts_interval() -> None:
    """`schedule-create` принимает `--interval` в секундах."""
    parser = build_parser()
    args = parser.parse_args(["schedule-create", "--interval", "120"])
    assert args.cmd == "schedule-create"
    assert args.interval == 120.0


def test_cmd_reports_prints_registry(
    lab_root: Path,
    temporal_settings_fixture: TemporalSettings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`reports` печатает реестр `_reports/index.json` (история + latest)."""
    report_id = _publish_fixture_report(temporal_settings_fixture)
    code = cmd_reports(temporal_settings_fixture)
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["latest"] == report_id
    assert len(payload["reports"]) == 1


def test_cmd_reports_open_prints_markdown(
    lab_root: Path,
    temporal_settings_fixture: TemporalSettings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`reports-open` печатает markdown отчёта по `report_id`."""
    report_id = _publish_fixture_report(temporal_settings_fixture)
    code = cmd_reports_open(temporal_settings_fixture, report_id=report_id)
    assert code == 0
    assert "тело отчёта" in capsys.readouterr().out


def test_cmd_reports_open_missing_returns_one(
    lab_root: Path,
    temporal_settings_fixture: TemporalSettings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Неизвестный `report_id` → код 1 и пометка `not found`."""
    code = cmd_reports_open(temporal_settings_fixture, report_id="ghost")
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["action"] == "not found"


def test_cmd_status_without_server_reports_error(
    lab_root: Path,
    make_temporal_settings: Callable[..., TemporalSettings],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`status` не падает без Temporal-сервера: печатает отчёты и ошибку расписаний."""
    settings = make_temporal_settings(TEMPORAL_ADDRESS="localhost:1")  # заведомо закрытый порт
    code = cmd_status(settings)
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schedule_id"] == settings.schedule_id
    assert payload["index_reports"] == settings.index_reports
    assert payload["reports"]["latest"] == ""
    # Сервер недоступен → расписания None и текст ошибки.
    assert payload["schedules"] is None
    assert payload["schedules_error"]
