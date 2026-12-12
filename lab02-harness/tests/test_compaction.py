"""Тесты компактификации: split/replace, срабатывание хука, сохранение пар, размер."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from langchain.agents.middleware import AgentState
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    ToolMessage,
)
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.runtime import Runtime

from anlp_core.config import Settings

from anlp_harness.budgets import BudgetLedger
from anlp_harness.cancel import CancellationToken
from anlp_harness.compaction import (
    SUMMARY_MARKER,
    CompactionMiddleware,
    is_summary_message,
    replace_history,
    split_history,
)
from anlp_harness.config import HarnessSettings
from anlp_harness.harness import build_harness

from helpers import make_limits
from helpers import ScriptedModel, tool_call


def _runtime() -> Runtime[None]:
    """Пустой runtime для прямого вызова хука в тесте."""
    return Runtime(context=None)


def _state(messages: list[BaseMessage]) -> AgentState[Any]:
    """Состояние агента с историей (для прямого вызова `before_model`)."""
    return cast("AgentState[Any]", {"messages": messages})


# --- unit: split/replace ---


def test_split_keeps_recent_turns() -> None:
    """head отделяется от свежего хвоста по границе пользовательского хода."""
    messages: list[BaseMessage] = [
        HumanMessage("ход 1"),
        AIMessage("ответ 1"),
        HumanMessage("ход 2"),
        AIMessage("ответ 2"),
        HumanMessage("ход 3"),
        AIMessage("ответ 3"),
    ]
    head, tail = split_history(messages, keep_turns=2)
    assert len(head) == 2
    assert len(tail) == 4
    assert isinstance(tail[0], HumanMessage)
    assert tail[0].content == "ход 2"


def test_split_preserves_tool_pairs() -> None:
    """Пара AI(tool_calls)+ToolMessage остаётся вместе в хвосте."""
    messages: list[BaseMessage] = [
        HumanMessage("ход 1"),
        AIMessage("ответ 1"),
        HumanMessage("ход 2"),
        tool_call("ls", {"path": "."}, "c1"),
        ToolMessage(content="файл a.md", tool_call_id="c1"),
        AIMessage("готово"),
    ]
    head, tail = split_history(messages, keep_turns=1)
    assert head == [HumanMessage("ход 1"), AIMessage("ответ 1")]
    assert isinstance(tail[1], AIMessage)
    assert tail[1].tool_calls[0]["id"] == "c1"
    assert isinstance(tail[2], ToolMessage)
    assert tail[2].tool_call_id == "c1"


def test_split_ignores_summary_as_turn() -> None:
    """Синтетическая сводка не считается свежим ходом."""
    summary = HumanMessage(content=SUMMARY_MARKER + "\nсводка", id="summary-1")
    messages: list[BaseMessage] = [
        summary,
        HumanMessage("ход 1"),
        AIMessage("ответ 1"),
        HumanMessage("ход 2"),
        AIMessage("ответ 2"),
    ]
    assert is_summary_message(summary) is True
    head, tail = split_history(messages, keep_turns=2)
    assert head == []
    assert len(tail) == 5


def test_split_no_cut_when_few_turns() -> None:
    """Если ходов не больше keep_turns — резать нечего."""
    messages: list[BaseMessage] = [HumanMessage("один"), AIMessage("ответ")]
    head, tail = split_history(messages, keep_turns=2)
    assert head == []
    assert tail == messages


def test_replace_history_shape() -> None:
    """Замена: RemoveMessage + HumanMessage-маркер + хвост."""
    tail: list[BaseMessage] = [HumanMessage("свежий ход"), AIMessage("ответ")]
    replacement = replace_history("сводка текста", tail)
    assert replacement[0].id == "__remove_all__"
    assert isinstance(replacement[1], HumanMessage)
    assert str(replacement[1].content).startswith(SUMMARY_MARKER)
    assert "сводка текста" in str(replacement[1].content)
    assert replacement[2:] == tail


# --- unit: middleware ---


def _middleware(
    model: ScriptedModel,
    ledger: BudgetLedger,
    *,
    working_context_limit: int,
    static_context_tokens: int = 0,
    keep_turns: int = 2,
) -> CompactionMiddleware:
    """Собрать CompactionMiddleware с тестовыми параметрами."""
    return CompactionMiddleware(
        model,
        ledger,
        CancellationToken(),
        working_context_limit=working_context_limit,
        output_reservation=0,
        margin_ratio=0.0,
        static_context_tokens=static_context_tokens,
        summary_chunk_tokens=10_000,
        keep_turns=keep_turns,
    )


def test_middleware_compacts_when_over_limit(tmp_path: Path) -> None:
    """Хук срабатывает, когда вход превышает рабочее окно, и уменьшает контекст."""
    ledger = BudgetLedger(tmp_path / "b.sqlite", make_limits())
    model = ScriptedModel(replies=[AIMessage(content="сводка фактов")])
    middleware = _middleware(model, ledger, working_context_limit=500)

    messages: list[BaseMessage] = [
        HumanMessage("ход 1 " + "слово " * 300),
        AIMessage("ответ 1 " + "слово " * 300),
        HumanMessage("ход 2"),
        AIMessage("ответ 2"),
        HumanMessage("ход 3"),
        AIMessage("ответ 3"),
    ]
    before = middleware.estimate_tokens(messages)
    update = middleware.before_model(_state(messages), _runtime())
    assert update is not None
    new_messages = cast("list[BaseMessage]", update["messages"])
    # Первый элемент — RemoveMessage(REMOVE_ALL_MESSAGES).
    assert new_messages[0].id == "__remove_all__"
    # Сводка присутствует.
    assert any(is_summary_message(m) for m in new_messages)
    # Контекст уменьшился (RemoveMessage не считается за контент).
    after = middleware.estimate_tokens(new_messages)
    assert after < before
    assert middleware.compactions == 1
    ledger.close()


def test_middleware_no_compaction_when_fits(tmp_path: Path) -> None:
    """Если вход влезает, хук ничего не делает."""
    ledger = BudgetLedger(tmp_path / "b.sqlite", make_limits())
    model = ScriptedModel(replies=[])
    middleware = _middleware(model, ledger, working_context_limit=100_000)
    update = middleware.before_model(_state([HumanMessage("коротко")]), _runtime())
    assert update is None
    assert middleware.compactions == 0
    ledger.close()


def test_middleware_charges_compaction_budget(tmp_path: Path) -> None:
    """Вызов суммаризации заряжается в бюджет компактификаций."""
    ledger = BudgetLedger(tmp_path / "b.sqlite", make_limits(compactions=1))
    model = ScriptedModel(replies=[AIMessage(content="сводка")])
    middleware = _middleware(model, ledger, working_context_limit=300)
    messages: list[BaseMessage] = [
        HumanMessage("ход 1 " + "слово " * 400),
        AIMessage("ответ 1"),
        HumanMessage("ход 2"),
        AIMessage("ответ 2"),
        HumanMessage("ход 3"),
        AIMessage("ответ 3"),
    ]
    update = middleware.before_model(_state(messages), _runtime())
    assert update is not None
    assert ledger.spent("compactions") == 1
    ledger.close()


def test_middleware_pauses_when_budget_exhausted(tmp_path: Path) -> None:
    """При исчерпании бюджета компактификаций — пауза с причиной, не рекурсия."""
    ledger = BudgetLedger(tmp_path / "b.sqlite", make_limits(compactions=0))
    model = ScriptedModel(replies=[AIMessage(content="сводка")])
    middleware = _middleware(model, ledger, working_context_limit=300)
    messages: list[BaseMessage] = [
        HumanMessage("ход 1 " + "слово " * 400),
        AIMessage("ответ 1"),
        HumanMessage("ход 2"),
        AIMessage("ответ 2"),
        HumanMessage("ход 3"),
        AIMessage("ответ 3"),
    ]
    update = middleware.before_model(_state(messages), _runtime())
    assert update is not None
    assert update.get("jump_to") == "end"
    ledger.close()


def test_middleware_recursion_guard(tmp_path: Path) -> None:
    """Повторный вход во время компактификации не запускает вторую."""
    ledger = BudgetLedger(tmp_path / "b.sqlite", make_limits())
    model = ScriptedModel(replies=[AIMessage(content="сводка")])
    middleware = _middleware(model, ledger, working_context_limit=300)
    middleware.compacting = True
    update = middleware.before_model(
        _state([HumanMessage("ход 1 " + "слово " * 400)]), _runtime()
    )
    assert update is None
    assert middleware.compactions == 0
    ledger.close()


# --- graph: хук реально подключён и срабатывает в графе ---


async def test_graph_compaction_triggers_and_shrinks(
    settings: Settings,
    harness_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    ledger: BudgetLedger,
) -> None:
    """В графе компактификация срабатывает автоматически и уменьшает контекст.

    Компактификация режет по границам пользовательских ходов, поэтому для
    срабатывания в истории нужно больше одного завершённого хода.
    """
    harness_settings.output_reservation = 0
    harness_settings.estimation_margin_ratio = 0.0
    harness_settings.working_context_limit = 9000
    harness_settings.budget_steps = 20
    model = ScriptedModel(
        replies=[
            AIMessage(content="сводка завершённых сегментов"),
            AIMessage(content="итог"),
        ]
    )
    harness = await build_harness(
        settings=settings,
        harness=harness_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
    )
    long_turn = "ход " + "слово " * 2000
    seed: list[Any] = [
        HumanMessage(long_turn),
        AIMessage("ответ 1"),
        HumanMessage(long_turn),
        AIMessage("ответ 2"),
        HumanMessage("прочитай большой файл"),
    ]
    config = harness.run_config("compact-graph")
    await harness.agent.ainvoke({"messages": seed}, config)
    assert harness.compaction.compactions >= 1


async def test_graph_keeps_tool_pairs_after_compaction(
    settings: Settings,
    harness_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    ledger: BudgetLedger,
) -> None:
    """После компактификации история валидна: нет «висячих» tool-результатов."""
    harness_settings.output_reservation = 0
    harness_settings.estimation_margin_ratio = 0.0
    harness_settings.working_context_limit = 9000
    model = ScriptedModel(
        replies=[
            AIMessage(content="сводка завершённых сегментов"),
            AIMessage(content="итог"),
        ]
    )
    harness = await build_harness(
        settings=settings,
        harness=harness_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
    )
    long_turn = "ход " + "слово " * 2000
    seed: list[Any] = [
        HumanMessage(long_turn),
        AIMessage("ответ 1"),
        HumanMessage(long_turn),
        tool_call("ls", {"path": "."}, "c1"),
        ToolMessage(content="файл a.md", tool_call_id="c1"),
        AIMessage("готово"),
        HumanMessage("текущий ход"),
    ]
    config = harness.run_config("compact-pairs")
    result = await harness.agent.ainvoke({"messages": seed}, config)
    messages: list[Any] = list(result["messages"])
    tool_ids = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}
    ai_ids = {
        call["id"]
        for m in messages
        if isinstance(m, AIMessage) and m.tool_calls
        for call in m.tool_calls
    }
    # Каждому tool-результату соответствует вызов в истории (пары не разорваны).
    assert tool_ids <= ai_ids


async def test_graph_pauses_when_fixed_prompt_too_large(
    settings: Settings,
    harness_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    ledger: BudgetLedger,
) -> None:
    """Если фиксированный промпт+резерв сами не влезают — пауза с причиной."""
    harness_settings.working_context_limit = 100
    model = ScriptedModel(replies=[AIMessage(content="не должно дойти")])
    harness = await build_harness(
        settings=settings,
        harness=harness_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
    )
    config = harness.run_config("fixed-too-large")
    result = await harness.agent.ainvoke({"messages": [HumanMessage("привет")]}, config)
    texts = [str(m.content) for m in result["messages"]]
    assert any("[PAUSED]" in t for t in texts)
