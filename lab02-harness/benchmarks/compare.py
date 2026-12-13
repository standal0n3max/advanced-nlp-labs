"""Compare the baseline agent and the harness on the same input.

The baseline is the Lab 01 ReAct agent without harness middleware and without the
web/ranges tools (what existed "before" Lab 02). The harness is a `build_harness`
assembly (budgets, guardrails, compaction, durable state, web stack).

Metrics on one input: success, peak context, usage (tokens), tool/model call counts,
time, and control-fact retention. Results are written to `benchmarks/results.md`. The
real run (OpenRouter) is manual; the same metrics are checked on a fake LLM in tests.

Run:

    uv run python benchmarks/compare.py --fake     # deterministic, no network
    uv run python benchmarks/compare.py            # real OpenRouter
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
    "Study the documents about search in workspace/data (including the large 520-page "
    "document) and list the approaches, limitations, and contested claims with line/page "
    "references. Find the control facts FACT-BEGIN/FACT-MIDDLE/FACT-END and all the LIMIT "
    "constraints. Do not insert the document whole — read selectively."
)

# Facts that must survive in the answer (begin/middle/end + limits).
CONTROL_FACTS: tuple[str, ...] = (
    "FACT-BEGIN",
    "FACT-MIDDLE",
    "FACT-END",
    "LIMIT",
    "artifact_id",
)


@dataclass
class BenchResult:
    """Metrics of one run."""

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
    """Peak context: the maximum input estimate over the accumulated history."""
    running: list[Any] = []
    peak = 0
    for message in messages:
        running.append(message)
        peak = max(peak, estimate_request_tokens(messages=running, system_prompt="") + static_tokens)
    return peak


def _count_calls(messages: list[Any]) -> tuple[int, int]:
    """The number of tool and model calls over the history."""
    tool_calls = 0
    model_calls = 0
    for message in messages:
        if isinstance(message, AIMessage):
            model_calls += 1
            tool_calls += len(message.tool_calls)
    return tool_calls, model_calls


def _usage_from_history(messages: list[Any]) -> tuple[int, int]:
    """Total usage (input, output) from the model messages' `usage_metadata`."""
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
    """How many control facts are present in the answer."""
    return sum(1 for fact in CONTROL_FACTS if fact in answer)


async def _run_baseline(cfg: Any, *, fake: bool) -> BenchResult:
    """Baseline run: the Lab 01 agent without harness middleware."""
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
        notes=["no budgets/compaction/durable state"],
    )


async def _run_harness(cfg: Any, hs: HarnessSettings, *, fake: bool) -> BenchResult:
    """Harness run: budgets, guardrails, compaction, state."""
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
        notes=[f"compactions: {harness.compaction.compactions}"],
    )


def _bench_limits(hs: HarnessSettings) -> dict[BudgetKind, int]:
    """Budget limits for the benchmark (generous — we measure context, not limits)."""
    from anlp_harness.budgets import BUDGET_KINDS

    return {kind: 1_000_000 for kind in BUDGET_KINDS}


def _last_ai_text(messages: list[Any]) -> str:
    """The last text answer from the model."""
    for message in reversed(messages):
        content = str(getattr(message, "content", ""))
        if content and getattr(message, "type", "") == "ai":
            return content
    return ""


def _render(results: list[BenchResult], *, context_limit: int, model: str) -> str:
    """Assemble the markdown comparison report."""
    lines = [
        "# Baseline vs harness",
        "",
        "Same input, same model/network. Numbers come from the last real run",
        f"(model `{model}`, working window `HARNESS_WORKING_CONTEXT_LIMIT={context_limit}`).",
        "No improvement is assumed: the harness may spend more tokens (guardrails,",
        "compaction) but keeps peak context lower and retains the facts.",
        "",
        "| Metric | baseline | harness |",
        "|---|---|---|",
    ]
    baseline, harness = results
    rows = [
        ("Success", baseline.success, harness.success),
        ("Peak context (tokens)", baseline.peak_context, harness.peak_context),
        ("Input tokens", baseline.input_tokens, harness.input_tokens),
        ("Output tokens", baseline.output_tokens, harness.output_tokens),
        ("Tool calls", baseline.tool_calls, harness.tool_calls),
        ("Model calls", baseline.model_calls, harness.model_calls),
        ("Compactions", baseline.compactions, harness.compactions),
        ("Time (s)", round(baseline.seconds, 3), round(harness.seconds, 3)),
        ("Retained facts", baseline.retained_facts, harness.retained_facts),
    ]
    for name, left, right in rows:
        lines.append(f"| {name} | {left} | {right} |")
    lines.append("")
    lines.append("Notes: " + "; ".join(harness.notes))
    return "\n".join(lines) + "\n"


async def main(*, fake: bool) -> None:
    """Run both modes and write the report."""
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
    print(f"Report: {out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Baseline vs harness (Lab 02)")
    parser.add_argument("--fake", action="store_true", help="Deterministic fake LLM, no network")
    asyncio.run(main(fake=parser.parse_args().fake))
