"""Общие фикстуры тестов Lab 04: временный корень лабы и настройки Temporal."""

from __future__ import annotations

from pathlib import Path

import pytest
from beartype import beartype

from anlp_core.config import Settings
from anlp_temporal.config import TemporalEnv, TemporalSettings, temporal_settings


@pytest.fixture
def lab_root(tmp_path: Path) -> Path:
    """Временный корень лабы с пустыми workspace/input/data/_reports/skills/traces."""
    for name in ("skills", "traces"):
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
    workspace = tmp_path / "workspace"
    for name in ("input", "data", "_reports"):
        (workspace / name).mkdir(parents=True, exist_ok=True)
    return tmp_path


@pytest.fixture
def settings(lab_root: Path) -> Settings:
    """Базовые настройки лабы, привязанные к временному корню."""
    return Settings(ANLP_LAB_ROOT=lab_root)


@pytest.fixture
def temporal_settings_fixture(settings: Settings) -> TemporalSettings:
    """Настройки Lab 04 для тестов: мгновенная стабильность, малый интервал."""
    env = TemporalEnv(
        TEMPORAL_STABILITY_SECONDS=0.0,
        TEMPORAL_INGEST_INTERVAL_SECONDS=0.1,
        TEMPORAL_REPORT_INTERVAL_SECONDS=60.0,
    )
    return temporal_settings(base=settings, env=env)


@beartype
def write_input(lab_root: Path, name: str, text: str = "hello") -> Path:
    """Записать файл в `workspace/input/` и вернуть путь."""
    target = lab_root / "workspace" / "input" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target
