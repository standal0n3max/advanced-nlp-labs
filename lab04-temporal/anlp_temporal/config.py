"""Настройки Lab 04: базовые пути лабы + параметры Temporal и отчётов.

`TemporalSettings` — **композиция**, а не наследование (как `NavSettings` Lab 03 и
`HarnessSettings` Lab 02): поле `base` держит общий `anlp_core.config.Settings`
лабы (пути workspace/skills/traces/runtime, LLM, ES), а поля Temporal (адрес,
namespace, очередь, интервалы, id расписания, индекс отчётов, `_reports`, лимиты
Activity) добавляет только Lab 04.

База берётся через `settings_for_lab("lab04-temporal")` — это изоляция путей
(грабля Lab 02: иначе `skills_dir`/`traces_dir`/`runtime_dir` уедут в Lab 01).
"""

from __future__ import annotations

from pathlib import Path

from beartype import beartype
from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from anlp_core.config import REPO_ROOT, Settings, settings_for_lab

# Имя папки лабы в репозитории (совпадает с lab_root по умолчанию).
TEMPORAL_LAB = "lab04-temporal"


class TemporalEnv(BaseSettings):
    """Параметры Lab 04 из окружения/`.env` (только специфичные для Temporal)."""

    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    # Подключение к Temporal Service (dev-server по умолчанию).
    address: str = Field(default="localhost:7233", alias="TEMPORAL_ADDRESS")
    namespace: str = Field(default="default", alias="TEMPORAL_NAMESPACE")
    task_queue: str = Field(default="anlp-temporal", alias="TEMPORAL_TASK_QUEUE")

    # Периодичность и стабильность файлов.
    ingest_interval_seconds: float = Field(
        default=10.0, ge=0.1, alias="TEMPORAL_INGEST_INTERVAL_SECONDS"
    )
    stability_seconds: float = Field(
        default=5.0, ge=0.0, alias="TEMPORAL_STABILITY_SECONDS"
    )
    report_interval_seconds: float = Field(
        default=3600.0, ge=1.0, alias="TEMPORAL_REPORT_INTERVAL_SECONDS"
    )
    schedule_id: str = Field(default="anlp-topic-report", alias="TEMPORAL_SCHEDULE_ID")

    # Политика ретраев Activity и heartbeat.
    activity_max_attempts: int = Field(
        default=3, ge=1, alias="TEMPORAL_ACTIVITY_MAX_ATTEMPTS"
    )
    heartbeat_seconds: float = Field(
        default=30.0, ge=1.0, alias="TEMPORAL_HEARTBEAT_SECONDS"
    )

    # Отчёты Lab 04.
    index_reports: str = Field(default="anlp_l0_reports", alias="LAB04_INDEX_REPORTS")
    reports_dir: str = Field(default="_reports", alias="LAB04_REPORTS_DIR")
    fail_analyze_once: bool = Field(default=False, alias="LAB04_FAIL_ANALYZE_ONCE")


class TemporalSettings(BaseModel):
    """Скомпонованные настройки Lab 04: база лабы + параметры Temporal."""

    model_config = ConfigDict(frozen=True)

    base: Settings
    address: str
    namespace: str
    task_queue: str
    ingest_interval_seconds: float
    stability_seconds: float
    report_interval_seconds: float
    schedule_id: str
    activity_max_attempts: int
    heartbeat_seconds: float
    index_reports: str
    reports_dir: str
    fail_analyze_once: bool

    @property
    def workspace_root(self) -> Path:
        """Корень рабочего пространства лабы."""
        return self.base.workspace_root

    @property
    def input_dir(self) -> Path:
        """Папка входящих файлов для авто-ингеста (Task 1)."""
        return self.base.workspace_root / "input"

    @property
    def data_dir(self) -> Path:
        """Папка организованных документов корпуса."""
        return self.base.data_dir

    @property
    def reports_path(self) -> Path:
        """Папка отчётов по темам (`workspace/data/_reports` по умолчанию)."""
        return self.data_dir / self.reports_dir

    @property
    def manifest_path(self) -> Path:
        """Путь к замороженному `manifest.json` корпуса."""
        return self.base.workspace_root / "manifest.json"

    @property
    def catalog_path(self) -> Path:
        """Путь к Lab 01-совместимому `catalog.json`."""
        return self.base.catalog_path


@beartype
def temporal_settings(
    base: Settings | None = None, env: TemporalEnv | None = None
) -> TemporalSettings:
    """Собрать настройки Lab 04: база `settings_for_lab` + env-параметры.

    `base` и `env` можно передать явно (тесты): тогда окружение не читается.
    """
    cfg = base if base is not None else settings_for_lab(TEMPORAL_LAB)
    parameters = env if env is not None else TemporalEnv()
    return TemporalSettings(
        base=cfg,
        address=parameters.address,
        namespace=parameters.namespace,
        task_queue=parameters.task_queue,
        ingest_interval_seconds=parameters.ingest_interval_seconds,
        stability_seconds=parameters.stability_seconds,
        report_interval_seconds=parameters.report_interval_seconds,
        schedule_id=parameters.schedule_id,
        activity_max_attempts=parameters.activity_max_attempts,
        heartbeat_seconds=parameters.heartbeat_seconds,
        index_reports=parameters.index_reports,
        reports_dir=parameters.reports_dir,
        fail_analyze_once=parameters.fail_analyze_once,
    )


@beartype
def lab_settings(lab_name: str = TEMPORAL_LAB) -> Settings:
    """Базовые настройки лабы (пути workspace/skills/traces/runtime)."""
    return settings_for_lab(lab_name)
