"""Настройки харнесса Lab 02 (бюджеты, окно контекста, лимиты веба).

Базовые настройки лабы берутся из `anlp_core.config.settings_for_lab("lab02-harness")`
(пути workspace/skills/traces/runtime). Здесь — только специфичные для харнесса
параметры из `.env`, чтобы не менять замороженную схему `Settings`.

Класс `HarnessSettings` намеренно **не наследует** `Settings`: композиция вместо
наследования — джуниору проще видеть, какие поля добавлены харнессом.
"""

from __future__ import annotations

from pathlib import Path

from beartype import beartype
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from anlp_core.config import REPO_ROOT, Settings, settings_for_lab

# Имя папки лабы в репозитории (совпадает с lab_root по умолчанию).
HARNESS_LAB = "lab02-harness"


class HarnessSettings(BaseSettings):
    """Параметры харнесса: окно контекста, бюджеты, лимиты вывода и веба."""

    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    # Контекст модели.
    llm_context_window: int = Field(default=1_048_576, alias="LLM_CONTEXT_WINDOW")
    working_context_limit: int = Field(default=120_000, alias="HARNESS_WORKING_CONTEXT_LIMIT")
    output_reservation: int = Field(default=8_000, alias="HARNESS_OUTPUT_RESERVATION")
    estimation_margin_ratio: float = Field(default=0.05, alias="HARNESS_ESTIMATION_MARGIN_RATIO")
    # Максимум токенов на один вызов суммаризации при компактификации.
    summary_chunk_tokens: int = Field(default=40_000, alias="HARNESS_SUMMARY_CHUNK_TOKENS")

    # Бюджеты задачи.
    budget_llm_input_tokens: int = Field(default=4_000_000, alias="BUDGET_LLM_INPUT_TOKENS")
    budget_llm_output_tokens: int = Field(default=200_000, alias="BUDGET_LLM_OUTPUT_TOKENS")
    budget_steps: int = Field(default=80, alias="BUDGET_STEPS")
    budget_tool_calls: int = Field(default=120, alias="BUDGET_TOOL_CALLS")
    budget_web_searches: int = Field(default=20, alias="BUDGET_WEB_SEARCHES")
    budget_web_fetches: int = Field(default=40, alias="BUDGET_WEB_FETCHES")
    budget_compactions: int = Field(default=10, alias="BUDGET_COMPACTIONS")

    # Лимиты вывода инструментов (per-result и агрегат за шаг).
    max_tool_result_chars: int = Field(default=8_000, alias="MAX_TOOL_OUTPUT_CHARS")
    max_step_output_chars: int = Field(default=24_000, alias="HARNESS_MAX_STEP_OUTPUT_CHARS")

    # Веб-ресёрч (M3): поиск/чтение.
    web_search_max_results: int = Field(default=10, alias="WEB_SEARCH_MAX_RESULTS")
    web_search_timeout: float = Field(default=20.0, alias="WEB_SEARCH_TIMEOUT")
    web_fetch_max_redirects: int = Field(default=5, alias="WEB_FETCH_MAX_REDIRECTS")
    web_fetch_max_bytes: int = Field(default=2_000_000, alias="WEB_FETCH_MAX_BYTES")
    web_fetch_timeout: float = Field(default=20.0, alias="WEB_FETCH_TIMEOUT")
    web_fetch_retries: int = Field(default=2, alias="WEB_FETCH_RETRIES")

    # Дедлайн задачи в секундах (0 — без дедлайна) и путь артефактов.
    task_deadline_seconds: float = Field(default=0.0, alias="TASK_DEADLINE")
    artifacts_dir_raw: str = Field(default="", alias="ARTIFACTS_DIR")
    fixture_base_url: str = Field(default="", alias="FIXTURE_BASE_URL")


@beartype
def harness_settings() -> HarnessSettings:
    """Прочитать настройки харнесса из окружения/`.env` (без кэша — удобно в тестах)."""
    return HarnessSettings()


@beartype
def lab_settings(lab_name: str = HARNESS_LAB) -> Settings:
    """Настройки лабы (пути workspace/skills/traces/runtime) для харнесса."""
    return settings_for_lab(lab_name)


@beartype
def resolve_artifacts_dir(settings: Settings, harness: HarnessSettings) -> Path:
    """Каталог артефактов: `ARTIFACTS_DIR` или `<runtime_dir>/artifacts`."""
    raw = harness.artifacts_dir_raw.strip()
    if raw:
        return Path(raw).expanduser()
    return settings.runtime_dir / "artifacts"


@beartype
def budgets_db_path(settings: Settings) -> Path:
    """Путь к SQLite-файлу бюджета (персист расхода переживает рестарт)."""
    return settings.runtime_dir / "budgets.sqlite"
