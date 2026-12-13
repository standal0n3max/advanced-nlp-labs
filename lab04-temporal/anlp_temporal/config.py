"""Lab 04 settings: the lab's base paths plus Temporal and report parameters.

`TemporalSettings` is a **composition**, not inheritance (like `NavSettings` in Lab 03 and
`HarnessSettings` in Lab 02): the `base` field holds the lab's shared
`anlp_core.config.Settings` (workspace/skills/traces/runtime paths, LLM, ES), while only
Lab 04 adds the Temporal fields (address, namespace, queue, intervals, schedule id, report
index, `_reports`, Activity limits).

The base comes from `settings_for_lab("lab04-temporal")` — path isolation (a Lab 02 pitfall:
otherwise `skills_dir`/`traces_dir`/`runtime_dir` would drift into Lab 01).
"""

from __future__ import annotations

from pathlib import Path

from beartype import beartype
from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from anlp_core.config import REPO_ROOT, Settings, settings_for_lab

# The lab folder name in the repository (matches the default lab_root).
TEMPORAL_LAB = "lab04-temporal"


class TemporalEnv(BaseSettings):
    """Lab 04 parameters from the environment/`.env` (Temporal-specific only)."""

    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    # The Temporal Service connection (dev-server by default).
    address: str = Field(default="localhost:7233", alias="TEMPORAL_ADDRESS")
    namespace: str = Field(default="default", alias="TEMPORAL_NAMESPACE")
    task_queue: str = Field(default="anlp-temporal", alias="TEMPORAL_TASK_QUEUE")

    # Periodicity and file stability.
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

    # The Activity retry and heartbeat policy.
    activity_max_attempts: int = Field(
        default=3, ge=1, alias="TEMPORAL_ACTIVITY_MAX_ATTEMPTS"
    )
    heartbeat_seconds: float = Field(
        default=30.0, ge=1.0, alias="TEMPORAL_HEARTBEAT_SECONDS"
    )

    # Lab 04 reports.
    index_reports: str = Field(default="anlp_l0_reports", alias="LAB04_INDEX_REPORTS")
    reports_dir: str = Field(default="_reports", alias="LAB04_REPORTS_DIR")
    fail_analyze_once: bool = Field(default=False, alias="LAB04_FAIL_ANALYZE_ONCE")


class TemporalSettings(BaseModel):
    """The composed Lab 04 settings: the lab base + Temporal parameters."""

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
        """The lab workspace root."""
        return self.base.workspace_root

    @property
    def input_dir(self) -> Path:
        """The incoming-files folder for auto-ingest."""
        return self.base.workspace_root / "input"

    @property
    def data_dir(self) -> Path:
        """The folder of organized corpus documents."""
        return self.base.data_dir

    @property
    def reports_path(self) -> Path:
        """The topic-reports folder (`workspace/data/_reports` by default)."""
        return self.data_dir / self.reports_dir

    @property
    def manifest_path(self) -> Path:
        """The path to the corpus's frozen `manifest.json`."""
        return self.base.workspace_root / "manifest.json"

    @property
    def catalog_path(self) -> Path:
        """The path to the Lab 01-compatible `catalog.json`."""
        return self.base.catalog_path


@beartype
def temporal_settings(
    base: Settings | None = None, env: TemporalEnv | None = None
) -> TemporalSettings:
    """Compose the Lab 04 settings: a `settings_for_lab` base + env parameters.

    `base` and `env` can be passed explicitly (tests), so the environment is not read.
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
    """The lab's base settings (workspace/skills/traces/runtime paths)."""
    return settings_for_lab(lab_name)
