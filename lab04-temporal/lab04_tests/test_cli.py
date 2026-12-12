"""M1: CLI-поверхность детектора (`detect-once`, `detect-watch`)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from anlp_temporal.cli import build_parser, cmd_detect_once, outcome_payload
from anlp_temporal.config import TemporalSettings
from anlp_temporal.detect import Detector

from .conftest import write_input


def test_parser_has_detect_commands() -> None:
    """CLI содержит команды детектора из прогона 1."""
    parser = build_parser()
    actions = [a for a in parser._actions if a.dest == "cmd"]  # noqa: SLF001 - проверка парсера
    choices = set(actions[0].choices or {})
    assert {"detect-once", "detect-watch"} <= choices


def test_parser_accepts_watch_interval() -> None:
    """`detect-watch` принимает интервал в секундах."""
    parser = build_parser()
    args = parser.parse_args(["detect-watch", "--interval", "2.5"])
    assert args.cmd == "detect-watch"
    assert args.interval == 2.5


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
