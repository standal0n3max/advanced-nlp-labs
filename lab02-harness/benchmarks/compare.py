"""Сравнение baseline-агента и харнесса на одном входе (ТЗ Lab 02).

Baseline — ReAct-агент Lab 01 без харнесс-middleware и без веб/ranges-инструментов
(то, что было бы «до» Lab 02). Harness — сборка `build_harness` (бюджеты, guardrails,
компактификация, durable-состояние, веб-стек).

Метрики на одном входе: успех, пиковый контекст, usage (токены), число вызовов
инструментов/модели, время и сохранность контрольных фактов. Результаты пишутся в
`benchmarks/results.md`. Реальный прогон (OpenRouter) — вручную; на fake-LLM те же
метрики проверяются в тестах.

Запуск:

    uv run python benchmarks/compare.py --fake     # детерминированно, без сети
    uv run python benchmarks/compare.py            # реальный OpenRouter
"""

from __future__ import annotations

import argparse
import asyncio
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from anlp_core.config import settings_for_lab
from anlp_agent.agent import build_organizer_agent

from anlp_harness.budgets import BudgetKind, BudgetLedger
from anlp_harness.config import HarnessSettings, harness_settings
from anlp_harness.context import estimate_request_tokens
from anlp_harness.harness import build_harness
from anlp_harness.state import StateStore

PROMPT = (
    "Изучи документы про поиск в workspace/data (включая большой документ на 520 "
    "страниц) и перечисли подходы, ограничения и спорные утверждения со ссылками на "
    "строки/страницы. Найди контрольные факты FACT-BEGIN/FACT-MIDDLE/FACT-END и все "
    "ограничения LIMIT. Не вставляй документ целиком — читай выборочно."
)

# Факты, которые обязаны сохраниться в ответе (начало/середина/конец + лимиты).
CONTROL_FACTS: tuple[str, ...] = (
    "FACT-BEGIN",
    "FACT-MIDDLE",
    "FACT-END",
    "LIMIT",
    "artifact_id",
)


@dataclass
class BenchResult:
    """Метрики одного прогона."""

    name: str
    success: bool
    peak_context: int
    input_tokens: int
    output_tokens: int
    tool_calls: int
    model_calls: int
    seconds: float
    retained_facts: int
    compactions: int = 0
    answer: str = ""
    notes: list[str] = field(default_factory=list[str])


def _peak_context(messages: list[Any], static_tokens: int) -> int:
    """Пиковый контекст: максимум оценки входа по накопленной истории."""
    running: list[Any] = []
    peak = 0
    for message in messages:
        running.append(message)
        peak = max(peak, estimate_request_tokens(messages=running, system_prompt="") + static_tokens)
    return peak


def _count_calls(messages: list[Any]) -> tuple[int, int]:
    """Число вызовов инструментов и модели по истории."""
    tool_calls = 0
    model_calls = 0
    for message in messages:
        if isinstance(message, AIMessage):
            model_calls += 1
            tool_calls += len(message.tool_calls)
    return tool_calls, model_calls


def _usage_from_history(messages: list[Any]) -> tuple[int, int]:
    """Суммарный usage (input, output) из `usage_metadata` сообщений модели."""
    total_in = 0
    total_out = 0
    for message in messages:
        usage = getattr(message, "usage_metadata", None)
        if isinstance(usage, dict):
            usage_map = cast("dict[str, Any]", usage)
            total_in += int(usage_map.get("input_tokens", 0) or 0)
            total_out += int(usage_map.get("output_tokens", 0) or 0)
    return total_in, total_out


def _retained(answer: str) -> int:
    """Сколько контрольных фактов присутствует в ответе."""
    return sum(1 for fact in CONTROL_FACTS if fact in answer)


async def _run_baseline(cfg: Any, *, fake: bool) -> BenchResult:
    """Прогон baseline: агент Lab 01 без харнесс-middleware."""
    from compare_support import fake_model

    model = fake_model() if fake else None
    tracer = None
    agent: Any = await build_organizer_agent(
        settings=cfg, chat_model=model, checkpointer=InMemorySaver(), tracer=tracer, include_mcp=False
    )
    config: dict[str, Any] = {"configurable": {"thread_id": "baseline"}, "recursion_limit": 60}
    start = time.perf_counter()
    result: dict[str, Any] = await agent.ainvoke({"messages": [HumanMessage(PROMPT)]}, config)
    elapsed = time.perf_counter() - start
    messages = cast(list[Any], result.get("messages", []))
    answer = _last_ai_text(messages)
    tool_calls, model_calls = _count_calls(messages)
    usage_in, usage_out = _usage_from_history(messages)
    return BenchResult(
        name="baseline",
        success=bool(answer),
        peak_context=_peak_context(messages, 0),
        input_tokens=usage_in,
        output_tokens=usage_out,
        tool_calls=tool_calls,
        model_calls=model_calls,
        seconds=elapsed,
        retained_facts=_retained(answer),
        answer=answer,
        notes=["без бюджетов/компактификации/durable-состояния"],
    )


async def _run_harness(cfg: Any, hs: HarnessSettings, *, fake: bool) -> BenchResult:
    """Прогон харнесса: бюджеты, guardrails, компактификация, состояние."""
    from compare_support import fake_model

    model = fake_model() if fake else None
    store = StateStore(cfg.runtime_dir / "bench_state.sqlite")
    ledger = BudgetLedger(cfg.runtime_dir / "bench_budgets.sqlite", _bench_limits(hs), task_id="bench")
    harness = await build_harness(
        settings=cfg,
        harness=hs,
        chat_model=model,
        checkpointer=InMemorySaver(),
        include_mcp=False,
        ledger=ledger,
        task_id="bench",
        state=store,
    )
    start = time.perf_counter()
    result = await harness.agent.ainvoke({"messages": [HumanMessage(PROMPT)]}, harness.run_config("bench"))
    elapsed = time.perf_counter() - start
    messages = cast(list[Any], result.get("messages", []))
    answer = _last_ai_text(messages)
    tool_calls, model_calls = _count_calls(messages)
    snapshot = ledger.snapshot()
    return BenchResult(
        name="harness",
        success=bool(answer),
        peak_context=_peak_context(messages, 0),
        input_tokens=snapshot["llm_input_tokens"]["spent"],
        output_tokens=snapshot["llm_output_tokens"]["spent"],
        tool_calls=tool_calls,
        model_calls=model_calls,
        seconds=elapsed,
        retained_facts=_retained(answer),
        compactions=harness.compaction.compactions,
        answer=answer,
        notes=[f"компактификаций: {harness.compaction.compactions}"],
    )


def _bench_limits(hs: HarnessSettings) -> dict[BudgetKind, int]:
    """Лимиты бюджета для бенчмарка (щедрые — мерим контекст, а не лимиты)."""
    from anlp_harness.budgets import BUDGET_KINDS

    return {kind: 1_000_000 for kind in BUDGET_KINDS}


def _last_ai_text(messages: list[Any]) -> str:
    """Последний текстовый ответ модели."""
    for message in reversed(messages):
        content = str(getattr(message, "content", ""))
        if content and getattr(message, "type", "") == "ai":
            return content
    return ""


def _render(results: list[BenchResult], *, context_limit: int, model: str) -> str:
    """Собрать markdown-отчёт сравнения."""
    lines = [
        "# Baseline vs harness",
        "",
        "Один и тот же вход, одна и та же модель/сеть. Числа — из последнего реального",
        f"прогона (модель `{model}`, рабочее окно `HARNESS_WORKING_CONTEXT_LIMIT={context_limit}`).",
        "Улучшение не предполагается: harness может тратить больше токенов (guardrails,",
        "компактификация), но держит пиковый контекст ниже и сохраняет факты.",
        "",
        "| Метрика | baseline | harness |",
        "|---|---|---|",
    ]
    baseline, harness = results
    rows = [
        ("Успех", baseline.success, harness.success),
        ("Пиковый контекст (токены)", baseline.peak_context, harness.peak_context),
        ("Input-токены", baseline.input_tokens, harness.input_tokens),
        ("Output-токены", baseline.output_tokens, harness.output_tokens),
        ("Вызовов инструментов", baseline.tool_calls, harness.tool_calls),
        ("Вызовов модели", baseline.model_calls, harness.model_calls),
        ("Компактификаций", baseline.compactions, harness.compactions),
        ("Время (с)", round(baseline.seconds, 3), round(harness.seconds, 3)),
        ("Сохранённых фактов", baseline.retained_facts, harness.retained_facts),
    ]
    for name, left, right in rows:
        lines.append(f"| {name} | {left} | {right} |")
    lines.append("")
    lines.append("Примечания: " + "; ".join(harness.notes))
    return "\n".join(lines) + "\n"


async def main(*, fake: bool) -> None:
    """Прогнать оба режима и записать отчёт."""
    cfg = settings_for_lab("lab02-harness")
    hs = harness_settings()
    if fake:
        hs.working_context_limit = 9000
        hs.output_reservation = 0
        hs.estimation_margin_ratio = 0.0
    baseline = await _run_baseline(cfg, fake=fake)
    harness = await _run_harness(cfg, hs, fake=fake)
    report = _render(
        [baseline, harness],
        context_limit=hs.working_context_limit,
        model="fake-LLM" if fake else cfg.llm_model,
    )
    out = Path(__file__).parent / "results.md"
    out.write_text(report, encoding="utf-8")
    print(report)
    print(f"Отчёт: {out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Baseline vs harness (Lab 02)")
    parser.add_argument("--fake", action="store_true", help="Детерминированный fake-LLM, без сети")
    asyncio.run(main(fake=parser.parse_args().fake))
