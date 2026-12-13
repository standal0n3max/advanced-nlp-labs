"""Tests for the state CLI commands: status/pause/resume/cancel/limits/state/history.

The CLI runs in a separate process — an honest check that "every call is a new process,
state lives in SQLite". MCP is disabled (`--no-mcp`); no network is needed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
LAB = Path(__file__).resolve().parents[1]


def _runtime_dir(lab_root: Path) -> Path:
    """The lab runtime directory as `Settings` computes it."""
    from anlp_core.config import Settings

    return Settings(ANLP_LAB_ROOT=lab_root).runtime_dir


def _run(args: list[str], lab_root: Path) -> subprocess.CompletedProcess[str]:
    """Run the CLI in a subprocess with an isolated lab root."""
    env = dict(os.environ)
    env["ANLP_LAB_ROOT"] = str(lab_root)
    env["PYTHONPATH"] = f"{LAB}:{REPO / 'common'}"
    return subprocess.run(
        [sys.executable, "-m", "anlp_harness.cli", *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(LAB),
        check=False,
    )


def _prepare(lab_root: Path) -> None:
    """Prepare a temporary lab root and clean its runtime directory."""
    for name in ("workspace", "skills", "traces", "runtime"):
        (lab_root / name).mkdir(parents=True, exist_ok=True)
    # runtime lives in REPO/runtime/<lab name> and is reused across pytest runs
    # (the tmp directory name repeats) — clean it so the state is fresh.
    runtime = _runtime_dir(lab_root)
    if runtime.exists():
        for child in runtime.iterdir():
            if child.is_file():
                child.unlink()


def test_cli_limits_raises_without_reset(tmp_path: Path) -> None:
    """limits raises a limit without resetting the accumulated spend."""
    _prepare(tmp_path)
    first = _run(["--no-mcp", "--no-trace", "--task-id", "cli", "limits", "--steps", "200"], tmp_path)
    assert first.returncode == 0, first.stderr
    payload = json.loads(first.stdout)
    assert payload["budget"]["steps"]["limit"] == 200
    assert payload["budget"]["steps"]["spent"] == 0


def test_cli_status_and_history(tmp_path: Path) -> None:
    """status and history return a JSON snapshot without errors."""
    _prepare(tmp_path)
    status = _run(["--no-mcp", "--no-trace", "--task-id", "cli", "status"], tmp_path)
    assert status.returncode == 0, status.stderr
    assert json.loads(status.stdout)["task_id"] == "cli"

    history = _run(["--no-mcp", "--no-trace", "--task-id", "cli", "history"], tmp_path)
    assert history.returncode == 0, history.stderr
    assert "queue" in json.loads(history.stdout)


def test_cli_pause_resume_cancel_persist(tmp_path: Path) -> None:
    """Task status persists between CLI calls (process restart)."""
    _prepare(tmp_path)
    # Move the task to running via a direct StateStore (emulating a started turn).
    from anlp_harness.state import StateStore

    store = StateStore(_runtime_dir(tmp_path) / "task_state.sqlite")
    store.init_task("cli", goal="goal")
    store.set_status("cli", "running")
    store.close()

    paused = _run(["--no-mcp", "--no-trace", "--task-id", "cli", "pause"], tmp_path)
    assert paused.returncode == 0, paused.stderr
    assert json.loads(paused.stdout)["status"]["status"] == "paused"

    resumed = _run(["--no-mcp", "--no-trace", "--task-id", "cli", "resume"], tmp_path)
    assert json.loads(resumed.stdout)["status"]["status"] == "running"

    cancelled = _run(["--no-mcp", "--no-trace", "--task-id", "cli", "cancel"], tmp_path)
    assert json.loads(cancelled.stdout)["status"]["status"] == "cancelled"


def test_cli_state_reports_persisted(tmp_path: Path) -> None:
    """state shows the persisted task goal in a new process."""
    _prepare(tmp_path)
    from anlp_harness.state import StateStore

    store = StateStore(_runtime_dir(tmp_path) / "task_state.sqlite")
    store.init_task("cli", goal="research a topic", topic="state storage")
    store.close()

    state = _run(["--no-mcp", "--no-trace", "--task-id", "cli", "state"], tmp_path)
    assert state.returncode == 0, state.stderr
    payload = json.loads(state.stdout)
    assert payload["goal"] == "research a topic"
    assert payload["topic"] == "state storage"
