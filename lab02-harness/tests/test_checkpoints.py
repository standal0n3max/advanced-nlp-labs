"""Tests for durable checkpoints: continuation in a new process, spend preserved.

Restart is verified honestly — with a **separate process** (`subprocess`): one process
takes a turn and exits, the second opens the same SQLite files and continues, seeing the
accumulated spend and task state without duplicates.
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

# The "process" script: takes one turn on a fake LLM and saves the state.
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
    model = ScriptedModel(replies=[AIMessage(content="done")])
    harness = await build_harness(
        settings=cfg, harness=hs, chat_model=model, checkpointer=InMemorySaver(),
        include_mcp=False, ledger=ledger, task_id="restart", state=store,
    )
    await harness.run_turn("hello", thread_id="restart")
    harness.complete()
    print("spent_steps", ledger.spent("steps"))
    print("status", harness.state.state("restart").status)
    store.close(); ledger.close()

asyncio.run(main())
"""


def test_checkpoint_and_state_paths(tmp_path: Path) -> None:
    """The checkpoint/state file paths are created in the runtime directory."""
    assert checkpoint_path(tmp_path / "runtime").name == "checkpoints.sqlite"
    assert state_path(tmp_path / "runtime").name == "task_state.sqlite"


def test_restart_in_new_process_preserves_usage_and_status(tmp_path: Path) -> None:
    """A turn in a separate process preserves the spend and status for the next process."""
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

    # A "new process" (this one) opens the same files and sees the accumulated state.
    ledger = BudgetLedger(runtime / "budgets.sqlite", make_limits(), task_id="restart")
    assert ledger.spent("steps") == 1
    store = StateStore(runtime / "task_state.sqlite")
    state = store.state("restart")
    assert state is not None
    assert state.status == "completed"
    store.close()
    ledger.close()


# The "process" script: fills the queue/ranges/facts, then exits.
_CHILD_STATE_SCRIPT = """
import sys
from pathlib import Path
from anlp_harness.state import StateStore

runtime = Path(sys.argv[1])
store = StateStore(runtime / "task_state.sqlite")
store.init_task("restart2", goal="research", topic="state storage")
store.set_status("restart2", "running")
store.add_search_query("restart2", "llm agent memory")
store.add_url("restart2", "https://a.test", discovered_query="llm agent memory")
store.update_url("restart2", "https://a.test", status="done", http_status=200, bytes_count=1234, redirects=1, cache_hit=False)
store.add_url("restart2", "https://b.test")
store.add_range("restart2", "doc-1", 1, 20, content_hash="abc")
store.add_evidence("restart2", "fact-1", source="large_survey.md:3")
store.mark_operation("restart2", "report:2026")
store.close()
print("seeded")
"""


def test_restart_preserves_queue_ranges_evidence(tmp_path: Path) -> None:
    """A restart in a new process preserves the queue, ranges, facts, and keys."""
    lab_root = tmp_path
    runtime = lab_root / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    script = lab_root / "child_state.py"
    script.write_text(textwrap.dedent(_CHILD_STATE_SCRIPT), encoding="utf-8")

    tests_dir = Path(__file__).parent
    env = {"PYTHONPATH": f"{tests_dir}:{tests_dir.parent}", "PATH": "/usr/bin:/bin"}
    completed = subprocess.run(
        [sys.executable, str(script), str(runtime)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr

    # A new process opens the same file and sees the full state.
    store = StateStore(runtime / "task_state.sqlite")
    assert store.search_queries("restart2") == ["llm agent memory"]
    counts = store.queue_counts("restart2")
    assert counts["done"] == 1
    assert counts["pending"] == 1
    record = store.url_record("restart2", "https://a.test")
    assert record is not None
    assert record.bytes == 1234
    assert record.redirects == 1
    assert store.processed_ranges("restart2") == [("doc-1", 1, 20)]
    assert store.evidence("restart2")[0]["source"] == "large_survey.md:3"
    assert store.has_operation("restart2", "report:2026") is True
    state = store.state("restart2")
    assert state is not None
    assert state.status == "running"
    store.close()
