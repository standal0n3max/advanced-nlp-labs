"""Настройки Lab 03: базовые пути лабы + параметры навигации L0/L1/L2.

`NavSettings` — **композиция**, а не наследование: поле `base` держит общий
`anlp_core.config.Settings` лабы (пути workspace/skills/traces/runtime, LLM, ES),
а поля индексов/страниц/scope добавляет только Lab 03. Так джуниору видно, что
именно приносит лаба, а замороженная схема `Settings` не меняется.

База берётся через `settings_for_lab("lab03-navigation")` — это изоляция путей
(грабля Lab 02: иначе `skills_dir`/`traces_dir`/`runtime_dir` уедут в Lab 01).
"""

from __future__ import annotations

from pathlib import Path

from beartype import beartype
from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from anlp_core.config import REPO_ROOT, Settings, settings_for_lab

# Имя папки лабы в репозитории (совпадает с lab_root по умолчанию).
NAV_LAB = "lab03-navigation"

# Идентификатор корпуса: попадает в L0 и manifest.json.
CORPUS_ID = NAV_LAB


class NavEnv(BaseSettings):
    """Параметры Lab 03 из окружения/`.env` (только специфичные для навигации)."""

    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    # Имена индексов Elasticsearch для трёх уровней.
    index_l0: str = Field(default="anlp_l0", alias="LAB03_INDEX_L0")
    index_l1: str = Field(default="anlp_l1", alias="LAB03_INDEX_L1")
    index_l2: str = Field(default="anlp_l2", alias="LAB03_INDEX_L2")

    # Размерность эмбеддингов (должна совпадать с EMBEDDING_MODEL).
    # baai/bge-m3 = 1024 (рабочая модель этого аккаунта OpenRouter: разрешён
    # только провайдер deepinfra, поэтому openai/text-embedding-3-small недоступен).
    embedding_dim: int = Field(default=1024, ge=1, alias="LAB03_EMBEDDING_DIM")

    # Размер одной страницы выдачи: ограничивает ответ, но не общий результат.
    page_size: int = Field(default=10, ge=1, alias="LAB03_PAGE_SIZE")

    # Лимиты scope (полный перебор документов/фрагментов/символов).
    scope_max_documents: int = Field(default=500, ge=1, alias="LAB03_SCOPE_MAX_DOCUMENTS")
    scope_max_fragments: int = Field(default=5000, ge=1, alias="LAB03_SCOPE_MAX_FRAGMENTS")
    scope_max_chars: int = Field(default=200_000, ge=1, alias="LAB03_SCOPE_MAX_CHARS")


class NavSettings(BaseModel):
    """Скомпонованные настройки Lab 03: база лабы + параметры навигации."""

    model_config = ConfigDict(frozen=True)

    base: Settings
    index_l0: str
    index_l1: str
    index_l2: str
    embedding_dim: int
    page_size: int
    scope_max_documents: int
    scope_max_fragments: int
    scope_max_chars: int

    @property
    def indexes(self) -> tuple[str, str, str]:
        """Имена индексов L0, L1, L2 в порядке уровней."""
        return (self.index_l0, self.index_l1, self.index_l2)

    @property
    def workspace_root(self) -> Path:
        """Корень рабочего пространства лабы."""
        return self.base.workspace_root

    @property
    def data_dir(self) -> Path:
        """Папка организованных документов корпуса."""
        return self.base.data_dir

    @property
    def incoming_dir(self) -> Path:
        """Папка новых файлов для ingestion (M2)."""
        return self.base.workspace_root / "incoming"

    @property
    def manifest_path(self) -> Path:
        """Путь к замороженному `manifest.json` корпуса."""
        return self.base.workspace_root / "manifest.json"

    @property
    def catalog_path(self) -> Path:
        """Путь к Lab 01-совместимому `catalog.json`."""
        return self.base.catalog_path


@beartype
def nav_settings(base: Settings | None = None, env: NavEnv | None = None) -> NavSettings:
    """Собрать настройки Lab 03: база `settings_for_lab` + env-параметры.

    `base` и `env` можно передать явно (тесты): тогда окружение не читается.
    """
    cfg = base if base is not None else settings_for_lab(NAV_LAB)
    parameters = env if env is not None else NavEnv()
    return NavSettings(
        base=cfg,
        index_l0=parameters.index_l0,
        index_l1=parameters.index_l1,
        index_l2=parameters.index_l2,
        embedding_dim=parameters.embedding_dim,
        page_size=parameters.page_size,
        scope_max_documents=parameters.scope_max_documents,
        scope_max_fragments=parameters.scope_max_fragments,
        scope_max_chars=parameters.scope_max_chars,
    )


@beartype
def lab_settings(lab_name: str = NAV_LAB) -> Settings:
    """Базовые настройки лабы (пути workspace/skills/traces/runtime)."""
    return settings_for_lab(lab_name)
