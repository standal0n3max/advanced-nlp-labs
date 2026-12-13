"""Lab 03 settings: the lab's base paths + the L0/L1/L2 navigation parameters.

`NavSettings` is **composition**, not inheritance: the `base` field holds the lab's
shared `anlp_core.config.Settings` (workspace/skills/traces/runtime paths, LLM, ES),
and only Lab 03 adds the index/page/scope fields. This makes it easy for a junior to
see exactly what the lab contributes, and the frozen `Settings` schema stays untouched.

The base comes from `settings_for_lab("lab03-navigation")` — path isolation (the Lab 02
trap: otherwise `skills_dir`/`traces_dir`/`runtime_dir` would leak into Lab 01).
"""

from __future__ import annotations

from pathlib import Path

from beartype import beartype
from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from anlp_core.config import REPO_ROOT, Settings, settings_for_lab

# The lab folder name in the repository (matches the default lab_root).
NAV_LAB = "lab03-navigation"

# The corpus identifier: it lands in L0 and manifest.json.
CORPUS_ID = NAV_LAB


class NavEnv(BaseSettings):
    """Lab 03 parameters from the environment/`.env` (navigation-specific only)."""

    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    # Elasticsearch index names for the three levels.
    index_l0: str = Field(default="anlp_l0", alias="LAB03_INDEX_L0")
    index_l1: str = Field(default="anlp_l1", alias="LAB03_INDEX_L1")
    index_l2: str = Field(default="anlp_l2", alias="LAB03_INDEX_L2")

    # Embedding dimension (must match EMBEDDING_MODEL).
    # baai/bge-m3 = 1024 (the working model for this OpenRouter account: only the
    # deepinfra provider is allowed, so openai/text-embedding-3-small is unavailable).
    embedding_dim: int = Field(default=1024, ge=1, alias="LAB03_EMBEDDING_DIM")

    # One result page: it bounds a response, not the overall result.
    page_size: int = Field(default=10, ge=1, alias="LAB03_PAGE_SIZE")

    # Scope limits (exhaustive scan of documents/fragments/characters).
    scope_max_documents: int = Field(default=500, ge=1, alias="LAB03_SCOPE_MAX_DOCUMENTS")
    scope_max_fragments: int = Field(default=5000, ge=1, alias="LAB03_SCOPE_MAX_FRAGMENTS")
    scope_max_chars: int = Field(default=200_000, ge=1, alias="LAB03_SCOPE_MAX_CHARS")


class NavSettings(BaseModel):
    """Composed Lab 03 settings: the lab base + the navigation parameters."""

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
        """The L0, L1, L2 index names in level order."""
        return (self.index_l0, self.index_l1, self.index_l2)

    @property
    def workspace_root(self) -> Path:
        """The lab workspace root."""
        return self.base.workspace_root

    @property
    def data_dir(self) -> Path:
        """The folder of organized corpus documents."""
        return self.base.data_dir

    @property
    def incoming_dir(self) -> Path:
        """The folder of new files for ingestion."""
        return self.base.workspace_root / "incoming"

    @property
    def manifest_path(self) -> Path:
        """Path to the frozen corpus `manifest.json`."""
        return self.base.workspace_root / "manifest.json"

    @property
    def catalog_path(self) -> Path:
        """Path to the Lab 01-compatible `catalog.json`."""
        return self.base.catalog_path


@beartype
def nav_settings(base: Settings | None = None, env: NavEnv | None = None) -> NavSettings:
    """Assemble Lab 03 settings: the `settings_for_lab` base + env parameters.

    `base` and `env` can be passed explicitly (tests): then the environment is not read.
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
    """The lab's base settings (workspace/skills/traces/runtime paths)."""
    return settings_for_lab(lab_name)
