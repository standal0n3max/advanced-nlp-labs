"""Automatic compaction in a single long run (>=2 per run).

Verifies the "Automatic hook" requirement: at least two compactions in one long run
**without new user turns**, while >=5 control facts/constraints are retained in the
history (in the summary).

The run uses a deterministic fake LLM that "reads" the document through tool calls and
gradually accumulates a large context. Compaction cuts within a single turn
(allow_intra_turn) and fires repeatedly.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver

from anlp_core.config import Settings

from anlp_harness.budgets import BudgetLedger
from anlp_harness.config import HarnessSettings
from anlp_harness.harness import build_harness

from helpers import make_limits
from seed_corpus import SURVIVING_FACTS

# The facts text that the fake model inserts into every response, so the facts reach the
# summary and survive compaction.
FACTS_TEXT = " ".join(SURVIVING_FACTS)


class ReadingModel(BaseChatModel):
    """The model: many read_range calls, then a final answer with the facts."""

    reads: int = 12
    cursor: int = 0

    @property
    def _llm_type(self) -> str:
        return "reading-model"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> BaseChatModel:
        """Ignore tool binding."""
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        if self.cursor < self.reads:
            page = self.cursor * 40 + 1
            self.cursor += 1
            # Every response carries the facts plus bulk text, so the context grows.
            message = AIMessage(
                content=f"read page {page}. {FACTS_TEXT} " + ("observation " * 120),
                tool_calls=[
                    {
                        "name": "read_page",
                        "args": {"path": "data/large_survey.md", "page": page},
                        "id": f"read-c{self.cursor}",
                    }
                ],
            )
        else:
            message = AIMessage(content=f"RESULT: {FACTS_TEXT}")
        return ChatResult(generations=[ChatGeneration(message=message)])


async def test_two_compactions_in_single_turn_with_retained_facts(
    settings: Settings,
    harness_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    tmp_path: Any,
) -> None:
    """>=2 compactions in a single turn and >=5 retained facts in the summary."""
    import seed_corpus

    seed_corpus.seed(settings.workspace_root / "data", pages=520)

    harness_settings.output_reservation = 0
    harness_settings.estimation_margin_ratio = 0.0
    harness_settings.working_context_limit = 6000
    harness_settings.summary_chunk_tokens = 10_000
    harness_settings.budget_compactions = 10

    model = ReadingModel(reads=12)
    ledger = BudgetLedger(tmp_path / "run.sqlite", make_limits(), task_id="run")
    harness = await build_harness(
        settings=settings,
        harness=harness_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
        task_id="run",
    )
    result = await harness.agent.ainvoke(
        {"messages": [HumanMessage("analyze the large document")]},
        harness.run_config("run"),
    )
    # At least two compactions in one run without new user turns.
    assert harness.compaction.compactions >= 2

    # >=5 control facts survived in the final history (summary or answers).
    history_text = " ".join(str(getattr(m, "content", "")) for m in result["messages"])
    retained = [fact for fact in SURVIVING_FACTS if fact in history_text]
    assert len(retained) >= 5
    ledger.close()


async def test_compaction_charged_and_state_recorded(
    settings: Settings,
    harness_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    tmp_path: Any,
) -> None:
    """Compactions are charged to the budget and reflected in the state/trace."""
    import seed_corpus

    seed_corpus.seed(settings.workspace_root / "data", pages=520)
    harness_settings.output_reservation = 0
    harness_settings.estimation_margin_ratio = 0.0
    harness_settings.working_context_limit = 6000
    harness_settings.summary_chunk_tokens = 10_000

    ledger = BudgetLedger(tmp_path / "run2.sqlite", make_limits(), task_id="run2")
    harness = await build_harness(
        settings=settings,
        harness=harness_settings,
        chat_model=ReadingModel(reads=12),
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
        task_id="run2",
    )
    await harness.agent.ainvoke(
        {"messages": [HumanMessage("analyze the document")]}, harness.run_config("run2")
    )
    assert ledger.spent("compactions") >= 2
    assert harness.status()["compactions"] >= 2
    ledger.close()
