"""Конфигурация окружения: единая точка чтения `.env` и настроек лабораторных.

Все настройки читаются из переменных окружения (файл `.env` в корне репозитория).
Секреты (ключ OpenRouter) не хранятся в коде и не коммитятся.

`Settings` — lab-агностичен: пути (`workspace_root`, `skills_dir`, `traces_dir`)
вычисляются от `lab_root` (папка конкретной лабы). Это позволяет Lab 02-04 иметь
собственные рабочие пространства и навыки, не форкая конфиг.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from beartype import beartype
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Корень репозитория advanced-nlp-labs/ (common/anlp_core/config.py -> ../../..)
REPO_ROOT = Path(__file__).resolve().parents[2]

# Лаба по умолчанию (обратная совместимость с Lab 01).
DEFAULT_LAB = "lab01-agent"


class Settings(BaseSettings):
    """Настройки, читаемые из переменных окружения (или `.env`).

    `lab_root` задаёт папку лабы (по умолчанию — корень репозитория). От неё
    считаются `workspace_root`, `skills_dir`, `traces_dir`.
    """

    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    # Папка лабы: от неё вычисляются рабочие пути (env ANLP_LAB_ROOT).
    # По умолчанию — папка Lab 01 (обратная совместимость).
    lab_root: Path = Field(default=REPO_ROOT / DEFAULT_LAB, alias="ANLP_LAB_ROOT")

    # LLM (OpenAI-совместимый клиент -> OpenRouter)
    openrouter_api_key: str = Field(default="", alias="OPENROUTER_API_KEY")
    llm_model: str = Field(default="deepseek/deepseek-v4.1-flash", alias="LLM_MODEL")
    llm_base_url: str = Field(default="https://openrouter.ai/api/v1", alias="LLM_BASE_URL")
    embedding_model: str = Field(
        default="openai/text-embedding-3-small", alias="EMBEDDING_MODEL"
    )

    # Elasticsearch
    es_url: str = Field(default="http://localhost:9200", alias="ES_URL")
    es_index_excerpts: str = Field(default="anlp_excerpts", alias="ES_INDEX_EXCERPTS")

    # MCP-сервер Elasticsearch (AeaZer/mcp-elasticsearch, нативный stdio)
    mcp_es_command: str = Field(default="mcp-elasticsearch", alias="MCP_ES_COMMAND")
    mcp_es_addresses: str = Field(
        default="http://localhost:9200", alias="MCP_ES_ADDRESSES"
    )
    mcp_es_version: str = Field(default="8", alias="MCP_ES_VERSION")

    # Лимиты инструментов
    max_tool_output_chars: int = Field(default=8000, alias="MAX_TOOL_OUTPUT_CHARS")
    web_fetch_timeout: float = Field(default=20.0, alias="WEB_FETCH_TIMEOUT")
    web_fetch_max_bytes: int = Field(default=2_000_000, alias="WEB_FETCH_MAX_BYTES")

    @property
    def workspace_root(self) -> Path:
        """Корень рабочего пространства лабы (`<lab_root>/workspace`)."""
        return self.lab_root / "workspace"

    @property
    def input_dir(self) -> Path:
        """Папка входящих документов."""
        return self.workspace_root / "input"

    @property
    def data_dir(self) -> Path:
        """Папка организованных документов."""
        return self.workspace_root / "data"

    @property
    def catalog_path(self) -> Path:
        """Путь к сервисному каталогу документов."""
        return self.workspace_root / "catalog.json"

    @property
    def skills_dir(self) -> Path:
        """Папка skills лабы."""
        return self.lab_root / "skills"

    @property
    def traces_dir(self) -> Path:
        """Папка трейсов лабы."""
        return self.lab_root / "traces"

    @property
    def runtime_dir(self) -> Path:
        """Локальное состояние (SQLite checkpoints), отдельное для каждой лабы."""
        return REPO_ROOT / "runtime" / self.lab_root.name


@beartype
@lru_cache(maxsize=None)
def settings_for_lab(lab_name: str = DEFAULT_LAB) -> Settings:
    """Вернуть настройки для конкретной лабы (папки репозитория).

    Кэшируется по имени лабы. Явно заданный `ANLP_LAB_ROOT` (в окружении/.env)
    имеет приоритет и перенаправляет пути (используется в тестах).
    """
    base = Settings()
    # Если ANLP_LAB_ROOT задан явно (не дефолт Lab 01) — уважаем его.
    if base.lab_root != REPO_ROOT / DEFAULT_LAB:
        return base
    return Settings(ANLP_LAB_ROOT=REPO_ROOT / lab_name)


@beartype
@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Настройки Lab 01 (обратная совместимость)."""
    return settings_for_lab(DEFAULT_LAB)
