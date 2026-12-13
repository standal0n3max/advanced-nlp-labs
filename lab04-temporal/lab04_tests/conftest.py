"""Общие фикстуры тестов Lab 04: временный корень лабы и настройки Temporal."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from beartype import beartype
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

from anlp_core.config import Settings
from anlp_temporal.config import TemporalEnv, TemporalSettings, temporal_settings


@beartype
async def _start_local_env() -> WorkflowEnvironment:
    """Запустить локальный Temporal dev-server с pydantic-конвертером.

    Обёртка нужна из-за неполной типизации `WorkflowEnvironment.start_local`
    (`reportUnknownMemberType` в strict-режиме pyright) — держим это в одном месте.
    """
    env: WorkflowEnvironment = await WorkflowEnvironment.start_local(  # pyright: ignore[reportUnknownMemberType]
        data_converter=pydantic_data_converter,
        dev_server_log_level="error",
    )
    return env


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


@pytest.fixture
def make_temporal_settings(
    settings: Settings,
) -> Callable[..., TemporalSettings]:
    """Фабрика настроек Lab 04 с переопределением env-параметров (для тестов M2)."""

    def _make(**overrides: Any) -> TemporalSettings:
        env = TemporalEnv(
            TEMPORAL_STABILITY_SECONDS=0.0,
            TEMPORAL_INGEST_INTERVAL_SECONDS=0.1,
            TEMPORAL_REPORT_INTERVAL_SECONDS=60.0,
            **overrides,
        )
        return temporal_settings(base=settings, env=env)

    return _make


@pytest.fixture
async def temporal_env() -> AsyncIterator[WorkflowEnvironment]:
    """Локальный Temporal dev-server с pydantic-конвертером (реальные Workflow)."""
    env = await _start_local_env()
    async with env:
        yield env


@beartype
def write_input(lab_root: Path, name: str, text: str = "hello") -> Path:
    """Записать файл в `workspace/input/` и вернуть путь."""
    target = lab_root / "workspace" / "input" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target
