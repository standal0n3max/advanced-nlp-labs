"""Общие фикстуры тестов Lab 02: временный корень лабы и настройки."""

from __future__ import annotations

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
    """Временный корень лабы с пустыми workspace/skills/traces."""
    for name in ("workspace", "skills", "traces"):
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
    return tmp_path


@pytest.fixture
def settings(lab_root: Path) -> Settings:
    """Настройки лабы, привязанные к временному корню."""
    return Settings(ANLP_LAB_ROOT=lab_root)


@pytest.fixture
def harness_settings(lab_root: Path) -> HarnessSettings:
    """Настройки харнесса для тестов (артефакты — во временный каталог)."""
    return HarnessSettings(ARTIFACTS_DIR=str(lab_root / "artifacts"))


@pytest.fixture
def ledger(lab_root: Path, request: pytest.FixtureRequest) -> Iterator[BudgetLedger]:
    """Изолированный бюджет в tmp_path (не пишет в runtime/ репозитория)."""
    item = BudgetLedger(lab_root / "budgets.sqlite", make_limits(), task_id=request.node.name)
    yield item
    item.close()


@pytest.fixture
def checkpointer() -> Iterator[InMemorySaver]:
    """In-memory чекпоинтер для графовых тестов."""
    yield InMemorySaver()


@pytest.fixture
def fixture_server() -> Iterator[FixtureServer]:
    """Локальный HTTP-сервер фикстур (редирект, недоступная, крупная страница)."""
    server = start_fixture_server()
    yield server
    server.stop()


@pytest.fixture
def web_settings(lab_root: Path, fixture_server: FixtureServer) -> HarnessSettings:
    """Настройки харнесса в фикстурном режиме (без сети, детерминированно)."""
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
    """Хранилище состояния задачи во временном каталоге."""
    store = StateStore(lab_root / "task_state.sqlite")
    yield store
    store.close()
