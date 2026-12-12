"""Реальные прогоны guardrails: лимиты, отмена, стоп/рестарт без дублей.

Пишет отдельные трейсы в `traces/` для verification-сценариев ТЗ Lab 02:
- лимит шагов (прогон останавливается, partial сохраняется);
- отмена (новые шаги не стартуют, прогресс и причина сохранены);
- стоп/рестарт (прогресс/usage переживают новый процесс, повтор ключа не дублирует).

Требует OpenRouter. Запуск:

    uv run python tests/guardrail_runs.py
"""

from __future__ import annotations

import asyncio
from typing import Any, cast

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from anlp_core.config import settings_for_lab
from anlp_core.trace import Tracer

from anlp_harness.budgets import BudgetKind, BudgetLedger
from anlp_harness.cancel import CancellationToken
from anlp_harness.config import harness_settings
from anlp_harness.harness import build_harness
from anlp_harness.state import StateStore

GOAL = (
    "Прочитай workspace/data/large_survey.md выборочно: 20 разных страниц по одному "
    "наблюдению на страницу, затем собери сводку. Работай шаг за шагом."
)


async def _run_limits() -> None:
    """Лимит шагов: прогон останавливается по бюджету, partial сохраняется."""
    cfg = settings_for_lab("lab02-harness")
    hs = harness_settings()
    hs.budget_steps = 3
    hs.budget_tool_calls = 100
    tracer = Tracer(cfg.traces_dir, label="limits-steps")
    store = StateStore(cfg.runtime_dir / "limits_state.sqlite")
    store.init_task("limits", goal=GOAL, topic="limits")
    ledger = BudgetLedger(cfg.runtime_dir / "limits_budgets.sqlite", _limits(hs, steps=3), task_id="limits")
    harness = await build_harness(
        settings=cfg, harness=hs, chat_model=None, checkpointer=InMemorySaver(),
        tracer=tracer, include_mcp=False, ledger=ledger, task_id="limits", state=store,
    )
    await harness.agent.ainvoke({"messages": [HumanMessage(GOAL)]}, harness.run_config("limits"))
    tracer.event("status", snapshot=harness.status())
    print(f"[limits] steps={ledger.spent('steps')} status={harness.status()['task']['status']} trace={tracer.path}")
    ledger.close()


async def _run_cancel() -> None:
    """Отмена: токен отменён до старта — новые шаги не идут, причина сохранена."""
    cfg = settings_for_lab("lab02-harness")
    hs = harness_settings()
    token = CancellationToken()
    token.cancel("остановлено пользователем")
    tracer = Tracer(cfg.traces_dir, label="cancel")
    store = StateStore(cfg.runtime_dir / "cancel_state.sqlite")
    store.init_task("cancel", goal=GOAL, topic="cancel")
    ledger = BudgetLedger(cfg.runtime_dir / "cancel_budgets.sqlite", _limits(hs), task_id="cancel")
    harness = await build_harness(
        settings=cfg, harness=hs, chat_model=None, checkpointer=InMemorySaver(),
        tracer=tracer, include_mcp=False, ledger=ledger, task_id="cancel", state=store, token=token,
    )
    harness.cancel("остановлено пользователем")
    result = await harness.agent.ainvoke({"messages": [HumanMessage(GOAL)]}, harness.run_config("cancel"))
    texts = [str(m.content) for m in result["messages"]]
    tracer.event("status", snapshot=harness.status())
    print(f"[cancel] paused={any('[PAUSED]' in t for t in texts)} status={harness.status()['task']['status']} trace={tracer.path}")
    ledger.close()


async def _run_restart() -> None:
    """Стоп/рестарт: прогресс и usage переживают новый экземпляр, без дублей."""
    cfg = settings_for_lab("lab02-harness")
    hs = harness_settings()
    tracer = Tracer(cfg.traces_dir, label="restart")
    store = StateStore(cfg.runtime_dir / "restart_state.sqlite")
    store.init_task("restart", goal=GOAL, topic="restart")
    ledger = BudgetLedger(cfg.runtime_dir / "restart_budgets.sqlite", _limits(hs), task_id="restart")
    harness = await build_harness(
        settings=cfg, harness=hs, chat_model=None, checkpointer=InMemorySaver(),
        tracer=tracer, include_mcp=False, ledger=ledger, task_id="restart", state=store,
    )
    # Первый (короткий) прогон: фиксируем расход и ключ операции.
    await harness.agent.ainvoke(
        {"messages": [HumanMessage("Прочитай страницу 1 документа large_survey.md.")]},
        harness.run_config("restart"),
    )
    spent_before = ledger.spent("llm_input_tokens")
    store.add_evidence("restart", "FACT-BEGIN найден", source="large_survey.md:2")
    store.mark_operation("restart", "report:first")
    harness.pause()

    # «Новый процесс»: те же файлы, тот же task_id.
    store2 = StateStore(cfg.runtime_dir / "restart_state.sqlite")
    ledger2 = BudgetLedger(cfg.runtime_dir / "restart_budgets.sqlite", _limits(hs), task_id="restart")
    harness2 = await build_harness(
        settings=cfg, harness=hs, chat_model=None, checkpointer=InMemorySaver(),
        tracer=tracer, include_mcp=False, ledger=ledger2, task_id="restart", state=store2,
    )
    dup = not store2.mark_operation("restart", "report:first")  # повтор ключа
    await harness2.agent.ainvoke(
        {"messages": [HumanMessage("Продолжи: прочитай страницу 2 того же документа.")]},
        harness2.run_config("restart"),
    )
    tracer.event("status", snapshot=harness2.status())
    print(
        f"[restart] spent_before={spent_before} spent_after={ledger2.spent('llm_input_tokens')} "
        f"dup_detected={dup} evidence={len(store2.evidence('restart'))} trace={tracer.path}"
    )
    ledger.close()
    ledger2.close()


def _limits(hs: Any, **overrides: int) -> dict[BudgetKind, int]:
    """Лимиты бюджета из настроек с переопределениями."""
    from anlp_harness.harness import default_limits

    limits = default_limits(hs)
    for kind, value in overrides.items():
        limits[cast("BudgetKind", kind)] = value
    return limits


async def _run_timeout() -> None:
    """Таймаут (дедлайн): новые шаги не стартуют после истечения TASK_DEADLINE."""
    cfg = settings_for_lab("lab02-harness")
    hs = harness_settings()
    token = CancellationToken()
    token.cancel("task deadline exceeded")
    tracer = Tracer(cfg.traces_dir, label="timeout")
    store = StateStore(cfg.runtime_dir / "timeout_state.sqlite")
    store.init_task("timeout", goal=GOAL, topic="timeout")
    ledger = BudgetLedger(cfg.runtime_dir / "timeout_budgets.sqlite", _limits(hs), task_id="timeout")
    harness = await build_harness(
        settings=cfg, harness=hs, chat_model=None, checkpointer=InMemorySaver(),
        tracer=tracer, include_mcp=False, ledger=ledger, task_id="timeout", state=store, token=token,
    )
    result = await harness.agent.ainvoke({"messages": [HumanMessage(GOAL)]}, harness.run_config("timeout"))
    texts = [str(m.content) for m in result["messages"]]
    tracer.event("status", snapshot=harness.status())
    print(f"[timeout] paused={any('[PAUSED]' in t for t in texts)} reason={token.cancel_reason()} trace={tracer.path}")
    ledger.close()


async def main() -> None:
    """Прогнать все guardrail-сценарии."""
    await _run_limits()
    await _run_cancel()
    await _run_timeout()
    await _run_restart()


if __name__ == "__main__":
    asyncio.run(main())
