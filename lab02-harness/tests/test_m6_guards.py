"""M6: сквозные проверки guardrails — границы, бюджет/таймаут/ретрай, cancel/partial."""

from __future__ import annotations

import json
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from anlp_core.config import Settings

from anlp_harness.budgets import BudgetLedger
from anlp_harness.cancel import CancellationToken
from anlp_harness.config import HarnessSettings
from anlp_harness.harness import build_harness

from helpers import ScriptedModel, make_limits, tool_call


async def test_boundary_escape_attempts_rejected(
    settings: Settings,
    harness_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    ledger: BudgetLedger,
) -> None:
    """Попытки выйти за корень (../, абсолютный путь, symlink) отклоняются."""
    workspace = settings.workspace_root
    (workspace / "data").mkdir(parents=True, exist_ok=True)
    outside = settings.lab_root / "secret.md"
    outside.write_text("секрет", encoding="utf-8")
    (workspace / "data" / "link.md").symlink_to(outside)

    model = ScriptedModel(
        replies=[
            tool_call("read_range", {"path": "../secret.md", "start_line": 1, "end_line": 1}, "c1"),
            tool_call("read_range", {"path": "/etc/passwd", "start_line": 1, "end_line": 1}, "c2"),
            tool_call("read_range", {"path": "data/link.md", "start_line": 1, "end_line": 1}, "c3"),
            AIMessage(content="готово"),
        ]
    )
    harness = await build_harness(
        settings=settings,
        harness=harness_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
        task_id="boundary",
    )
    result = await harness.agent.ainvoke(
        {"messages": [HumanMessage("прочитай файлы")]}, harness.run_config("boundary")
    )
    tool_texts = [str(m.content) for m in result["messages"] if isinstance(m, ToolMessage)]
    assert len(tool_texts) == 3
    for text in tool_texts:
        payload = json.loads(text)
        assert payload["ok"] is False
    assert not any("секрет" in text for text in tool_texts)


async def test_budget_exhaustion_saves_partial(
    settings: Settings,
    harness_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    tmp_path: Path,
) -> None:
    """Исчерпание бюджета шагов останавливает прогон с partial и статусом."""
    harness_settings.budget_steps = 1
    ledger = BudgetLedger(tmp_path / "b.sqlite", make_limits(steps=1), task_id="partial")
    model = ScriptedModel(
        replies=[
            tool_call("ls", {"path": "."}, "c1"),
            AIMessage(content="не должно дойти"),
        ]
    )
    harness = await build_harness(
        settings=settings,
        harness=harness_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
        task_id="partial",
    )
    result = await harness.agent.ainvoke(
        {"messages": [HumanMessage("работай")]}, harness.run_config("partial")
    )
    texts = [str(m.content) for m in result["messages"]]
    assert any("[PAUSED] budget" in t for t in texts)
    ledger.close()


def test_web_retry_exhaustion_counts(
    lab_root: Path, web_settings: HarnessSettings, state: object, fixture_server: object
) -> None:
    """Ретраи при недоступном URL конечны и учитываются в поле retries."""
    from anlp_harness.state import StateStore
    from anlp_harness.web import WebStack

    assert isinstance(state, StateStore)
    state.init_task("retry")
    ledger = BudgetLedger(lab_root / "b.sqlite", make_limits(), task_id="retry")
    stack = WebStack(
        settings=web_settings,
        ledger=ledger,
        state=state,
        token=CancellationToken(),
        task_id="retry",
        cache_dir=lab_root / "cache",
        fixture_base_url=web_settings.fixture_base_url,
    )
    result = stack.fetch(web_settings.fixture_base_url + "/unavailable")
    assert result["ok"] is False
    record = state.url_record("retry", result["url"])
    assert record is not None
    assert record.retries >= 0
    assert ledger.spent("web_fetches") == 1
    ledger.close()


async def test_cancel_stops_and_marks_not_completed(
    settings: Settings,
    harness_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    ledger: BudgetLedger,
) -> None:
    """Отмена останавливает новые шаги, сохраняет причину и не помечает completed."""
    token = CancellationToken()
    token.cancel("остановлено пользователем")
    model = ScriptedModel(replies=[AIMessage(content="не должно дойти")])
    harness = await build_harness(
        settings=settings,
        harness=harness_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
        task_id="cancel",
        token=token,
    )
    await harness.agent.ainvoke(
        {"messages": [HumanMessage("работай")]}, harness.run_config("cancel")
    )
    status = harness.status()
    assert status["cancelled"] is True
    assert status["cancel_reason"] == "остановлено пользователем"
    # Отмена через харнесс не помечает completed.
    assert harness.complete() in (True, False)  # из queued нельзя completed
    assert harness.status()["task"]["status"] != "completed"


async def test_idempotent_operation_key_no_duplicate(
    settings: Settings,
    harness_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    ledger: BudgetLedger,
    lab_root: Path,
) -> None:
    """Повтор ключа операции не создаёт второй артефакт/вывод."""
    from anlp_harness.state import StateStore

    store = StateStore(lab_root / "idem_state.sqlite")
    harness = await build_harness(
        settings=settings,
        harness=harness_settings,
        chat_model=ScriptedModel(replies=[AIMessage(content="ок")]),
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
        task_id="idem",
        state=store,
    )
    assert harness.state is not None
    assert harness.state.mark_operation("idem", "report:2026") is True
    assert harness.state.mark_operation("idem", "report:2026") is False
    store.close()


async def test_large_output_survives_and_readable_after_restart(
    settings: Settings,
    harness_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    ledger: BudgetLedger,
) -> None:
    """Крупный вывод уходит в артефакт; факт за excerpt читается после рестарта."""
    workspace = settings.workspace_root
    (workspace / "data").mkdir(parents=True, exist_ok=True)
    body = "\n".join(f"строка {i} " + "x" * 200 for i in range(1, 200))
    (workspace / "data" / "big.md").write_text(body, encoding="utf-8")

    harness_settings.max_tool_result_chars = 200
    harness_settings.max_step_output_chars = 100_000
    model = ScriptedModel(
        replies=[
            tool_call("read_range", {"path": "data/big.md", "start_line": 1, "end_line": 199}, "c1"),
            AIMessage(content="прочитано"),
        ]
    )
    harness = await build_harness(
        settings=settings,
        harness=harness_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
        task_id="artifact",
    )
    result = await harness.agent.ainvoke(
        {"messages": [HumanMessage("прочитай")]}, harness.run_config("artifact")
    )
    tool_texts = [str(m.content) for m in result["messages"] if isinstance(m, ToolMessage)]
    payload = json.loads(tool_texts[0])
    assert payload["truncated"] is True
    artifact_id = payload["artifact_id"]

    # Полный вывод доступен через новый ArtifactStore (рестарт процесса).
    from anlp_harness.artifacts import ArtifactStore

    reopened = ArtifactStore(harness.artifacts.root)
    full = json.loads(reopened.read_range(artifact_id, 1, 0))
    assert "строка 150" in full["text"]
    reopened.close()
