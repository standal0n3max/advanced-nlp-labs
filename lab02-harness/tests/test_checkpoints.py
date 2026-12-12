"""Тесты durable-чекпоинтов: продолжение в новом процессе, сохранение расхода.

Рестарт проверяем честно — **отдельным процессом** (`subprocess`): один процесс
делает ход и завершается, второй открывает те же SQLite-файлы и продолжает, видя
накопленный расход и состояние задачи без дублей.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

from anlp_harness.budgets import BudgetLedger
from anlp_harness.checkpoints import checkpoint_path, state_path
from anlp_harness.state import StateStore

from helpers import make_limits

# Скрипт-«процесс»: делает один ход на fake-LLM и сохраняет состояние.
_CHILD_SCRIPT = """
import asyncio, sys
from pathlib import Path
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from anlp_core.config import Settings
from anlp_harness.budgets import BudgetLedger
from anlp_harness.config import HarnessSettings
from anlp_harness.harness import build_harness
from anlp_harness.state import StateStore
from helpers import ScriptedModel, make_limits

async def main():
    lab_root = Path(sys.argv[1])
    runtime = lab_root / "runtime"
    cfg = Settings(ANLP_LAB_ROOT=lab_root)
    hs = HarnessSettings(ARTIFACTS_DIR=str(lab_root / "artifacts"))
    ledger = BudgetLedger(runtime / "budgets.sqlite", make_limits(), task_id="restart")
    store = StateStore(runtime / "task_state.sqlite")
    model = ScriptedModel(replies=[AIMessage(content="готово")])
    harness = await build_harness(
        settings=cfg, harness=hs, chat_model=model, checkpointer=InMemorySaver(),
        include_mcp=False, ledger=ledger, task_id="restart", state=store,
    )
    await harness.run_turn("привет", thread_id="restart")
    harness.complete()
    print("spent_steps", ledger.spent("steps"))
    print("status", harness.state.state("restart").status)
    store.close(); ledger.close()

asyncio.run(main())
"""


def test_checkpoint_and_state_paths(tmp_path: Path) -> None:
    """Пути к файлам чекпоинтов/состояния создаются в runtime-каталоге."""
    assert checkpoint_path(tmp_path / "runtime").name == "checkpoints.sqlite"
    assert state_path(tmp_path / "runtime").name == "task_state.sqlite"


def test_restart_in_new_process_preserves_usage_and_status(tmp_path: Path) -> None:
    """Ход в отдельном процессе сохраняет расход и статус для следующего процесса."""
    lab_root = tmp_path
    for name in ("workspace", "skills", "traces"):
        (lab_root / name).mkdir(parents=True, exist_ok=True)
    runtime = lab_root / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    script = lab_root / "child_run.py"
    script.write_text(textwrap.dedent(_CHILD_SCRIPT), encoding="utf-8")

    tests_dir = Path(__file__).parent
    env = {"PYTHONPATH": f"{tests_dir}:{tests_dir.parent}", "PATH": "/usr/bin:/bin"}

    completed = subprocess.run(
        [sys.executable, str(script), str(lab_root)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert "spent_steps 1" in completed.stdout
    assert "status completed" in completed.stdout

    # Новый «процесс» (текущий) открывает те же файлы и видит накопленное.
    ledger = BudgetLedger(runtime / "budgets.sqlite", make_limits(), task_id="restart")
    assert ledger.spent("steps") == 1
    store = StateStore(runtime / "task_state.sqlite")
    state = store.state("restart")
    assert state is not None
    assert state.status == "completed"
    store.close()
    ledger.close()
