"""Общие фикстуры тестов Lab 03: временный корень лабы и настройки навигации."""

from __future__ import annotations

from pathlib import Path

import pytest

from anlp_core.config import Settings
from anlp_nav.config import NavEnv, NavSettings, nav_settings

from . import seed_corpus


@pytest.fixture
def lab_root(tmp_path: Path) -> Path:
    """Временный корень лабы с пустыми workspace/skills/traces."""
    for name in ("workspace", "skills", "traces"):
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
    return tmp_path


@pytest.fixture
def settings(lab_root: Path) -> Settings:
    """Базовые настройки лабы, привязанные к временному корню."""
    return Settings(ANLP_LAB_ROOT=lab_root)


@pytest.fixture
def nav_settings_fixture(settings: Settings) -> NavSettings:
    """Настройки навигации для тестов (база — временный корень лабы)."""
    return nav_settings(base=settings, env=NavEnv())


@pytest.fixture
def corpus_dir(lab_root: Path) -> Path:
    """Сгенерированный синтетический корпус в `workspace/data`."""
    data_dir = lab_root / "workspace" / "data"
    seed_corpus.seed(data_dir)
    seed_corpus.write_metadata(data_dir, lab_root / "workspace")
    return data_dir
