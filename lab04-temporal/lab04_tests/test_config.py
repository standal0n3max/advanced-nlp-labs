"""Lab 04 settings: composition, path isolation, defaults, and env overrides."""

from __future__ import annotations

from pathlib import Path

from anlp_core.config import Settings
from anlp_temporal.config import (
    TEMPORAL_LAB,
    TemporalEnv,
    temporal_settings,
)


def test_temporal_settings_isolates_paths(lab_root: Path) -> None:
    """The base comes from a `settings_for_lab`-compatible Settings (path isolation)."""
    settings = temporal_settings(base=Settings(ANLP_LAB_ROOT=lab_root))
    assert settings.workspace_root == lab_root / "workspace"
    assert settings.input_dir == lab_root / "workspace" / "input"
    assert settings.data_dir == lab_root / "workspace" / "data"
    assert settings.reports_path == lab_root / "workspace" / "data" / "_reports"
    assert settings.manifest_path == lab_root / "workspace" / "manifest.json"
    assert settings.catalog_path == lab_root / "workspace" / "catalog.json"


def test_temporal_settings_defaults() -> None:
    """Default address/namespace/queue, intervals, and report index."""
    settings = temporal_settings(
        base=Settings(ANLP_LAB_ROOT=Path("/tmp/anlp-temporal-test")),
        env=TemporalEnv(),
    )
    assert settings.address == "localhost:7233"
    assert settings.namespace == "default"
    assert settings.task_queue == "anlp-temporal"
    assert settings.ingest_interval_seconds > 0
    assert settings.stability_seconds >= 0
    assert settings.report_interval_seconds > 0
    assert settings.activity_max_attempts >= 1
    assert settings.heartbeat_seconds >= 1
    assert settings.index_reports == "anlp_l0_reports"
    assert settings.reports_dir == "_reports"
    assert settings.fail_analyze_once is False


def test_temporal_settings_accepts_env_overrides() -> None:
    """Lab 04 parameters are overridden by env settings."""
    settings = temporal_settings(
        base=Settings(ANLP_LAB_ROOT=Path("/tmp/anlp-temporal-test")),
        env=TemporalEnv(
            TEMPORAL_ADDRESS="temporal.example:7233",
            TEMPORAL_NAMESPACE="anlp",
            TEMPORAL_TASK_QUEUE="custom-queue",
            TEMPORAL_STABILITY_SECONDS=1.5,
            TEMPORAL_ACTIVITY_MAX_ATTEMPTS=5,
            LAB04_INDEX_REPORTS="reports_custom",
            LAB04_REPORTS_DIR="reports",
            LAB04_FAIL_ANALYZE_ONCE=True,
        ),
    )
    assert settings.address == "temporal.example:7233"
    assert settings.namespace == "anlp"
    assert settings.task_queue == "custom-queue"
    assert settings.stability_seconds == 1.5
    assert settings.activity_max_attempts == 5
    assert settings.index_reports == "reports_custom"
    assert settings.reports_path.name == "reports"
    assert settings.fail_analyze_once is True


def test_lab_name() -> None:
    """The lab name matches the repository folder."""
    assert TEMPORAL_LAB == "lab04-temporal"
