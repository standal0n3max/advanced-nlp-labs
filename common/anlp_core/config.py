"""Environment configuration: the single place that reads `.env` and lab settings.

All settings come from environment variables (the `.env` file in the repository
root). Secrets (the OpenRouter key) are never stored in code or committed.

`Settings` is lab-agnostic: the paths (`workspace_root`, `skills_dir`, `traces_dir`)
are derived from `lab_root` (a specific lab's folder). This lets Lab 02-04 keep their
own workspaces and skills without forking the config.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from beartype import beartype
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Repository root advanced-nlp-labs/ (common/anlp_core/config.py -> ../../..)
REPO_ROOT = Path(__file__).resolve().parents[2]

# Default lab (backward compatibility with Lab 01).
DEFAULT_LAB = "lab01-agent"


class Settings(BaseSettings):
    """Settings read from environment variables (or `.env`).

    `lab_root` sets the lab folder (the repository root by default). The
    `workspace_root`, `skills_dir`, and `traces_dir` paths are derived from it.
    """

    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    # Lab folder: the working paths are derived from it (env ANLP_LAB_ROOT).
    # Defaults to the Lab 01 folder (backward compatibility).
    lab_root: Path = Field(default=REPO_ROOT / DEFAULT_LAB, alias="ANLP_LAB_ROOT")

    # LLM (OpenAI-compatible client -> OpenRouter)
    openrouter_api_key: str = Field(default="", alias="OPENROUTER_API_KEY")
    llm_model: str = Field(default="deepseek/deepseek-v4.1-flash", alias="LLM_MODEL")
    llm_base_url: str = Field(default="https://openrouter.ai/api/v1", alias="LLM_BASE_URL")
    embedding_model: str = Field(
        default="openai/text-embedding-3-small", alias="EMBEDDING_MODEL"
    )

    # Elasticsearch
    es_url: str = Field(default="http://localhost:9200", alias="ES_URL")
    es_index_excerpts: str = Field(default="anlp_excerpts", alias="ES_INDEX_EXCERPTS")

    # Elasticsearch MCP server (AeaZer/mcp-elasticsearch, native stdio)
    mcp_es_command: str = Field(default="mcp-elasticsearch", alias="MCP_ES_COMMAND")
    mcp_es_addresses: str = Field(
        default="http://localhost:9200", alias="MCP_ES_ADDRESSES"
    )
    mcp_es_version: str = Field(default="8", alias="MCP_ES_VERSION")

    # Tool output limits
    max_tool_output_chars: int = Field(default=8000, alias="MAX_TOOL_OUTPUT_CHARS")
    web_fetch_timeout: float = Field(default=20.0, alias="WEB_FETCH_TIMEOUT")
    web_fetch_max_bytes: int = Field(default=2_000_000, alias="WEB_FETCH_MAX_BYTES")

    @property
    def workspace_root(self) -> Path:
        """Root of the lab workspace (`<lab_root>/workspace`)."""
        return self.lab_root / "workspace"

    @property
    def input_dir(self) -> Path:
        """Folder of incoming documents."""
        return self.workspace_root / "input"

    @property
    def data_dir(self) -> Path:
        """Folder of organized documents."""
        return self.workspace_root / "data"

    @property
    def catalog_path(self) -> Path:
        """Path to the service document catalog."""
        return self.workspace_root / "catalog.json"

    @property
    def skills_dir(self) -> Path:
        """The lab's skills folder."""
        return self.lab_root / "skills"

    @property
    def traces_dir(self) -> Path:
        """The lab's traces folder."""
        return self.lab_root / "traces"

    @property
    def runtime_dir(self) -> Path:
        """Local state (SQLite checkpoints), separate per lab."""
        return REPO_ROOT / "runtime" / self.lab_root.name


@beartype
@lru_cache(maxsize=None)
def settings_for_lab(lab_name: str = DEFAULT_LAB) -> Settings:
    """Return the settings for a specific lab (repository folder).

    Cached by lab name. An explicitly set `ANLP_LAB_ROOT` (in the environment or
    `.env`) takes priority and redirects the paths (used in tests).
    """
    base = Settings()
    # If ANLP_LAB_ROOT is set explicitly (not the Lab 01 default), honor it.
    if base.lab_root != REPO_ROOT / DEFAULT_LAB:
        return base
    return Settings(ANLP_LAB_ROOT=REPO_ROOT / lab_name)


@beartype
@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Lab 01 settings (backward compatibility)."""
    return settings_for_lab(DEFAULT_LAB)
