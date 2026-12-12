"""M4: главный агент и блокирующее делегирование deep/exhaustive субагентам.

Проверяем на детерминированной `DispatchModel` (без сети):
- состав инструментов main/deep/exhaustive;
- текстовую задачу и **отдельный контекст** вложенного агента;
- структурированный ответ делегата и списание расхода в бюджет родителя;
- делегирование exhaustive с покрытием scope и отсутствием top-k/вектора в трейсе.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from anlp_core.config import Settings
from anlp_core.trace import Tracer
from anlp_harness.config import HarnessSettings
from anlp_harness.harness import tools_from_agent
from anlp_nav.agents import (
    NavStack,
    build_exhaustive_agent,
    build_main_agent,
)
from anlp_nav.config import CORPUS_ID, nav_settings
from anlp_nav.levels import build_corpus_levels
from anlp_nav.search_tools import MemoryBackend

from . import seed_corpus
from .helpers import DispatchModel, tool_call

MAIN_MARKER = "главный агент"
DEEP_MARKER = "deep-субагент"
EXHAUSTIVE_MARKER = "exhaustive-субагент"


def _stack(
    tmp_path: Path, model: DispatchModel, *, tracer: Tracer | None = None
) -> NavStack:
    """Собрать корпус, MemoryBackend и `NavStack` с общим бюджетом/чекпоинтером."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    levels = build_corpus_levels(data_dir, CORPUS_ID)
    nav = nav_settings(base=Settings(ANLP_LAB_ROOT=tmp_path))
    hs = HarnessSettings(
        ARTIFACTS_DIR=str(tmp_path / "artifacts"),
        BUDGET_STEPS=200,
        BUDGET_TOOL_CALLS=200,
        BUDGET_LLM_INPUT_TOKENS=10**9,
        BUDGET_LLM_OUTPUT_TOKENS=10**9,
    )
    return NavStack(
        nav=nav,
        backend=MemoryBackend(levels),
        chat_model=model,
        checkpointer=InMemorySaver(),
        tracer=tracer,
        harness_settings=hs,
        task_id="main",
        runtime_override=tmp_path / "runtime",
    )


def _names(tools: list[Any]) -> set[str]:
    """Имена инструментов."""
    return {str(tool.name) for tool in tools}


def _deep_context(model: DispatchModel) -> str:
    """Склеенный контекст первого вызова deep-субагента."""
    for messages in model.seen:
        joined = "\n".join(messages)
        if joined.startswith("Ты — deep-субагент"):
            return joined
    raise AssertionError("Контекст deep-субагента не найден")


async def test_main_agent_has_all_tools_and_delegation(tmp_path: Path) -> None:
    """main получает 6 комбинаций + навигацию + оба делегата."""
    model = DispatchModel(routes={MAIN_MARKER: [AIMessage(content="ок")]})
    stack = _stack(tmp_path, model)
    main = await build_main_agent(stack)
    names = _names(tools_from_agent(main.agent))
    assert {
        "full_text_search",
        "grep_search",
        "vector_search",
        "l0_list",
        "l1_structure",
        "l2_read",
        "l2_list_sections",
        "delegate_deep",
        "delegate_exhaustive",
    } <= names


async def test_exhaustive_agent_has_no_vector_and_scan_tool(tmp_path: Path) -> None:
    """exhaustive не получает векторный поиск, но получает `exhaustive_scan`."""
    model = DispatchModel(routes={EXHAUSTIVE_MARKER: [AIMessage(content="ок")]})
    stack = _stack(tmp_path, model)
    exhaustive = await build_exhaustive_agent(stack, task_id="main:exhaustive")
    names = _names(tools_from_agent(exhaustive.agent))
    assert "vector_search" not in names
    assert "exhaustive_scan" in names
    assert {"full_text_search", "grep_search", "l0_list", "l1_structure", "l2_read"} <= names


async def test_delegate_deep_uses_separate_context(tmp_path: Path) -> None:
    """Делегат передаёт текст задачи и получает **отдельный** контекст."""
    model = DispatchModel(
        routes={
            MAIN_MARKER: [
                tool_call("delegate_deep", {"task": "исследуй кворум репликации"}, "d1"),
                AIMessage(content="Итог: кворум требует большинства."),
            ],
            DEEP_MARKER: [
                tool_call("grep_search", {"level": "l2", "substring": "FACT-CONTROL"}, "g1"),
                AIMessage(content="Кворум требует строгого большинства. fragment_id: abc"),
            ],
        }
    )
    stack = _stack(tmp_path, model)
    main = await build_main_agent(stack)
    result = await main.run_turn("сложный вопрос про кворум", thread_id="main-thread")

    deep_context = _deep_context(model)
    # Текст задачи передан делегату; контекст главного пользователя НЕ попал внутрь.
    assert "исследуй кворум репликации" in deep_context
    assert "сложный вопрос про кворум" not in deep_context
    # Итоговое сообщение главного опирается на вывод субагента.
    last = result["messages"][-1]
    assert "кворум" in str(last.content).lower()
    # Расход субагента списан в бюджет родителя (общий ledger).
    assert stack.ledger is not None
    assert stack.ledger.spent("steps") > 0
    assert stack.ledger.snapshot()["tool_calls"]["reserved"] > 0


async def test_delegate_deep_returns_structured_payload(tmp_path: Path) -> None:
    """Ответ делегата — структурированный JSON с evidence_refs и usage."""
    model = DispatchModel(
        routes={
            MAIN_MARKER: [
                tool_call("delegate_deep", {"task": "исследуй кворум"}, "d1"),
                AIMessage(content="готово"),
            ],
            DEEP_MARKER: [
                tool_call("l2_read", {"fragment_id": "probe", "radius": 0}, "g1"),
                AIMessage(content='Вывод со ссылкой {"fragment_id": "frag-1"}'),
            ],
        }
    )
    stack = _stack(tmp_path, model)
    main = await build_main_agent(stack)
    result = await main.run_turn("вопрос", thread_id="t-payload")

    tool_messages = [m for m in result["messages"] if getattr(m, "type", "") == "tool"]
    payload = json.loads(str(tool_messages[0].content))
    assert payload["ok"] is True
    assert payload["status"] == "completed"
    assert "conclusions" in payload
    assert payload["usage"]["steps"] > 0
    assert any("fragment_id" in ref for ref in payload["evidence_refs"])
    assert payload["evidence_refs"][0]["fragment_id"] == "frag-1"


async def test_delegate_exhaustive_covers_scope(tmp_path: Path) -> None:
    """Делегирование exhaustive покрывает scope и возвращает covered/uncovered."""
    tracer = Tracer(tmp_path, label="m4-exhaustive")
    model = DispatchModel(
        routes={
            MAIN_MARKER: [
                tool_call(
                    "delegate_exhaustive",
                    {"task": "перебери все документы про storage", "scope": "storage"},
                    "e1",
                ),
                AIMessage(content="Готово: обойден storage."),
            ],
            EXHAUSTIVE_MARKER: [
                tool_call(
                    "exhaustive_scan",
                    {"query": "FACT-CONTROL", "scope": "storage"},
                    "s1",
                ),
                AIMessage(content="Найдены контрольные факты storage."),
            ],
        }
    )
    stack = _stack(tmp_path, model, tracer=tracer)
    main = await build_main_agent(stack)
    result = await main.run_turn("найди все факты про storage", thread_id="t-exh")

    tool_messages = [m for m in result["messages"] if getattr(m, "type", "") == "tool"]
    payload = json.loads(str(tool_messages[0].content))
    assert payload["status"] == "completed"
    assert payload["coverage"]["documents_total"] == 8
    assert payload["coverage"]["documents_covered"] == 8
    assert payload["uncovered"] == []

    # В трейсе нет векторного поиска, но есть полный перебор.
    events = tracer.path.read_text(encoding="utf-8")
    assert "exhaustive_scan" in events
    assert "vector_search" not in events


async def test_delegate_exhaustive_records_task_text_in_trace(tmp_path: Path) -> None:
    """В трейсе видно естественно-языковое задание делегирования."""
    tracer = Tracer(tmp_path, label="m4-task")
    model = DispatchModel(
        routes={
            MAIN_MARKER: [
                tool_call(
                    "delegate_exhaustive",
                    {"task": "перечисли ограничения хранилищ", "scope": "storage"},
                    "e1",
                ),
                AIMessage(content="ок"),
            ],
            EXHAUSTIVE_MARKER: [
                tool_call("exhaustive_scan", {"query": "FACT-CONTROL", "scope": "storage"}, "s1"),
                AIMessage(content="готово"),
            ],
        }
    )
    stack = _stack(tmp_path, model, tracer=tracer)
    main = await build_main_agent(stack)
    await main.run_turn("перечисли ограничения", thread_id="t-task")

    events = tracer.path.read_text(encoding="utf-8")
    assert "перечисли ограничения хранилищ" in events
    assert "delegate_exhaustive" in events


async def test_delegate_exhaustive_partial_then_resume(tmp_path: Path) -> None:
    """Малый бюджет делегата даёт partial; повтор с resume=True завершает обход."""
    model = DispatchModel(
        routes={
            MAIN_MARKER: [
                tool_call(
                    "delegate_exhaustive",
                    {"task": "обойди storage", "scope": "storage", "max_fragments": 5},
                    "e1",
                ),
                tool_call(
                    "delegate_exhaustive",
                    {"task": "продолжи обход storage", "scope": "storage", "resume": True},
                    "e2",
                ),
                AIMessage(content="готово"),
            ],
            EXHAUSTIVE_MARKER: [
                tool_call(
                    "exhaustive_scan",
                    {"query": "FACT-CONTROL", "scope": "storage", "max_fragments": 5},
                    "s1",
                ),
                AIMessage(content="частично"),
                tool_call(
                    "exhaustive_scan",
                    {"query": "FACT-CONTROL", "scope": "storage", "resume": True},
                    "s2",
                ),
                AIMessage(content="полностью"),
            ],
        }
    )
    stack = _stack(tmp_path, model)
    main = await build_main_agent(stack)
    result = await main.run_turn("найди все факты про storage", thread_id="t-resume")

    tool_messages = [m for m in result["messages"] if getattr(m, "type", "") == "tool"]
    first = json.loads(str(tool_messages[0].content))
    second = json.loads(str(tool_messages[1].content))
    assert first["status"] == "partial"
    assert first["coverage"]["fragments_covered"] == 5
    assert second["status"] == "completed"
    assert second["coverage"]["fragments_covered"] == second["coverage"]["fragments_total"]
    assert second["uncovered"] == []
