"""Shared Lab 02 test fixtures: a temporary lab root and settings."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from anlp_core.config import Settings

from anlp_harness.budgets import BudgetLedger
from anlp_harness.config import HarnessSettings
from anlp_harness.fixtures import FixtureServer, start_fixture_server
from anlp_harness.state import StateStore

from helpers import make_limits


@pytest.fixture
def lab_root(tmp_path: Path) -> Path:
    """Temporary lab root with empty workspace/skills/traces.

    The lab's shared runtime directory (`runtime/<lab name>`) is reset so a test that
    relies on the default ledger starts from zero spend, not from a previous run.
    """
    for name in ("workspace", "skills", "traces"):
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
    runtime = Settings(ANLP_LAB_ROOT=tmp_path).runtime_dir
    if runtime.exists():
        shutil.rmtree(runtime, ignore_errors=True)
    return tmp_path


@pytest.fixture
def settings(lab_root: Path) -> Settings:
    """Lab settings bound to the temporary root."""
    return Settings(ANLP_LAB_ROOT=lab_root)


@pytest.fixture
def harness_settings(lab_root: Path) -> HarnessSettings:
    """Harness settings for tests (artifacts go to a temporary directory)."""
    return HarnessSettings(ARTIFACTS_DIR=str(lab_root / "artifacts"))


@pytest.fixture
def ledger(lab_root: Path, request: pytest.FixtureRequest) -> Iterator[BudgetLedger]:
    """Isolated budget in tmp_path (does not write to the repository's runtime/)."""
    item = BudgetLedger(lab_root / "budgets.sqlite", make_limits(), task_id=request.node.name)
    yield item
    item.close()


@pytest.fixture
def checkpointer() -> Iterator[InMemorySaver]:
    """In-memory checkpointer for graph tests."""
    yield InMemorySaver()


@pytest.fixture
def fixture_server() -> Iterator[FixtureServer]:
    """Local fixture HTTP server (redirect, unavailable, large page)."""
    server = start_fixture_server()
    yield server
    server.stop()


@pytest.fixture
def web_settings(lab_root: Path, fixture_server: FixtureServer) -> HarnessSettings:
    """Harness settings in fixture mode (no network, deterministic)."""
    return HarnessSettings(
        ARTIFACTS_DIR=str(lab_root / "artifacts"),
        FIXTURE_BASE_URL=fixture_server.base_url,
        WEB_FETCH_MAX_BYTES=5000,
        WEB_FETCH_RETRIES=1,
        WEB_FETCH_TIMEOUT=5,
        WEB_SEARCH_TIMEOUT=5,
    )


@pytest.fixture
def state(lab_root: Path) -> Iterator[StateStore]:
    """Task state store in a temporary directory."""
    store = StateStore(lab_root / "task_state.sqlite")
    yield store
    store.close()
