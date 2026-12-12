"""M0: настройки Lab 03 (композиция, изоляция путей, дефолты)."""

from __future__ import annotations

from pathlib import Path

from anlp_core.config import Settings
from anlp_nav.config import CORPUS_ID, NAV_LAB, NavEnv, nav_settings


def test_nav_settings_isolates_paths(lab_root: Path) -> None:
    """База берётся из `settings_for_lab`-совместимого Settings (изоляция путей)."""
    settings = nav_settings(base=Settings(ANLP_LAB_ROOT=lab_root))
    assert settings.workspace_root == lab_root / "workspace"
    assert settings.data_dir == lab_root / "workspace" / "data"
    assert settings.incoming_dir == lab_root / "workspace" / "incoming"
    assert settings.manifest_path == lab_root / "workspace" / "manifest.json"
    assert settings.catalog_path == lab_root / "workspace" / "catalog.json"


def test_nav_settings_defaults() -> None:
    """Дефолтные индексы, размерность и лимиты scope."""
    settings = nav_settings(base=Settings(ANLP_LAB_ROOT=Path("/tmp/anlp-nav-test")), env=NavEnv())
    assert settings.indexes == ("anlp_l0", "anlp_l1", "anlp_l2")
    assert settings.embedding_dim == 1536
    assert settings.page_size == 10
    assert settings.scope_max_documents >= 1
    assert settings.scope_max_fragments >= 1
    assert settings.scope_max_chars >= 1


def test_nav_settings_accepts_env_overrides() -> None:
    """Параметры навигации переопределяются env-настройками."""
    settings = nav_settings(
        base=Settings(ANLP_LAB_ROOT=Path("/tmp/anlp-nav-test")),
        env=NavEnv(LAB03_INDEX_L2="custom_l2", LAB03_PAGE_SIZE=25, LAB03_EMBEDDING_DIM=768),
    )
    assert settings.index_l2 == "custom_l2"
    assert settings.page_size == 25
    assert settings.embedding_dim == 768


def test_lab_names() -> None:
    """Имя лабы и корпуса совпадают с папкой репозитория."""
    assert NAV_LAB == "lab03-navigation"
    assert CORPUS_ID == NAV_LAB
