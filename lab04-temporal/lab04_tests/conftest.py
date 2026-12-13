"""Shared Lab 04 test fixtures: a temporary lab root and Temporal settings."""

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
    """Start a local Temporal dev-server with the pydantic converter.

    The wrapper exists because `WorkflowEnvironment.start_local` is incompletely typed
    (`reportUnknownMemberType` under pyright strict), so we keep it in one place.
    """
    env: WorkflowEnvironment = await WorkflowEnvironment.start_local(  # pyright: ignore[reportUnknownMemberType]
        data_converter=pydantic_data_converter,
        dev_server_log_level="error",
    )
    return env


@pytest.fixture
def lab_root(tmp_path: Path) -> Path:
    """A temporary lab root with empty workspace/input/data/_reports/skills/traces."""
    for name in ("skills", "traces"):
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
    workspace = tmp_path / "workspace"
    for name in ("input", "data", "_reports"):
        (workspace / name).mkdir(parents=True, exist_ok=True)
    return tmp_path


@pytest.fixture
def settings(lab_root: Path) -> Settings:
    """The lab base settings bound to the temporary root."""
    return Settings(ANLP_LAB_ROOT=lab_root)


@pytest.fixture
def temporal_settings_fixture(settings: Settings) -> TemporalSettings:
    """Lab 04 settings for tests: instant stability, a short interval."""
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
    """A Lab 04 settings factory with env overrides (for the Temporal tests)."""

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
    """A local Temporal dev-server with the pydantic converter (real Workflows)."""
    env = await _start_local_env()
    async with env:
        yield env


@beartype
def write_input(lab_root: Path, name: str, text: str = "hello") -> Path:
    """Write a file into `workspace/input/` and return its path."""
    target = lab_root / "workspace" / "input" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target
