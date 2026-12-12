"""Тесты CLI-команд состояния: status/pause/resume/cancel/limits/state/history.

CLI запускается отдельным процессом — это честная проверка «каждый вызов — новый
процесс, состояние в SQLite». MCP отключён (`--no-mcp`), сеть не нужна.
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
    """Runtime-каталог лабы так же, как его вычисляет `Settings`."""
    from anlp_core.config import Settings

    return Settings(ANLP_LAB_ROOT=lab_root).runtime_dir


def _run(args: list[str], lab_root: Path) -> subprocess.CompletedProcess[str]:
    """Запустить CLI в подпроцессе с изолированным корнем лабы."""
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
    """Подготовить временный корень лабы и очистить его runtime-каталог."""
    for name in ("workspace", "skills", "traces", "runtime"):
        (lab_root / name).mkdir(parents=True, exist_ok=True)
    # runtime лежит в REPO/runtime/<имя лабы> и переиспользуется между прогонами
    # pytest (имя tmp-каталога повторяется) — очищаем, чтобы состояние было чистым.
    runtime = _runtime_dir(lab_root)
    if runtime.exists():
        for child in runtime.iterdir():
            if child.is_file():
                child.unlink()


def test_cli_limits_raises_without_reset(tmp_path: Path) -> None:
    """limits поднимает лимит, не сбрасывая накопленный расход."""
    _prepare(tmp_path)
    first = _run(["--no-mcp", "--no-trace", "--task-id", "cli", "limits", "--steps", "200"], tmp_path)
    assert first.returncode == 0, first.stderr
    payload = json.loads(first.stdout)
    assert payload["budget"]["steps"]["limit"] == 200
    assert payload["budget"]["steps"]["spent"] == 0


def test_cli_status_and_history(tmp_path: Path) -> None:
    """status и history возвращают JSON-снимок без ошибок."""
    _prepare(tmp_path)
    status = _run(["--no-mcp", "--no-trace", "--task-id", "cli", "status"], tmp_path)
    assert status.returncode == 0, status.stderr
    assert json.loads(status.stdout)["task_id"] == "cli"

    history = _run(["--no-mcp", "--no-trace", "--task-id", "cli", "history"], tmp_path)
    assert history.returncode == 0, history.stderr
    assert "queue" in json.loads(history.stdout)


def test_cli_pause_resume_cancel_persist(tmp_path: Path) -> None:
    """Статус задачи сохраняется между вызовами CLI (рестарт процесса)."""
    _prepare(tmp_path)
    # Переводим задачу в running через прямой StateStore (эмуляция начатого хода).
    from anlp_harness.state import StateStore

    store = StateStore(_runtime_dir(tmp_path) / "task_state.sqlite")
    store.init_task("cli", goal="цель")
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
    """state показывает сохранённую цель задачи в новом процессе."""
    _prepare(tmp_path)
    from anlp_harness.state import StateStore

    store = StateStore(_runtime_dir(tmp_path) / "task_state.sqlite")
    store.init_task("cli", goal="исследовать тему", topic="state storage")
    store.close()

    state = _run(["--no-mcp", "--no-trace", "--task-id", "cli", "state"], tmp_path)
    assert state.returncode == 0, state.stderr
    payload = json.loads(state.stdout)
    assert payload["goal"] == "исследовать тему"
    assert payload["topic"] == "state storage"
