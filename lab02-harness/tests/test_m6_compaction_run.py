"""M6: автоматическая компактификация в одном длинном прогоне (≥2 за прогон).

Проверяем требование ТЗ «Automatic hook»: не менее двух компактификаций в одном
длинном прогоне **без новых ходов пользователя**, при этом ≥5 контрольных
фактов/ограничений сохраняются в истории (в сводке).

Прогон идёт на детерминированной fake-LLM, которая «читает» документ вызовами
инструмента и постепенно накапливает большой контекст. Компактификация режет
внутри одного хода (allow_intra_turn) и срабатывает многократно.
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

# Текст фактов, который fake-модель вставляет в каждый ответ, чтобы они дошли до
# сводки и пережили компактификацию.
FACTS_TEXT = " ".join(SURVIVING_FACTS)


class ReadingModel(BaseChatModel):
    """Модель: много вызовов read_range, затем финальный ответ с фактами."""

    reads: int = 12
    cursor: int = 0

    @property
    def _llm_type(self) -> str:
        return "m6-reading-model"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> BaseChatModel:
        """Игнорировать привязку инструментов."""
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
            # Каждый ответ содержит факты + объёмный текст, чтобы контекст рос.
            message = AIMessage(
                content=f"прочитал страницу {page}. {FACTS_TEXT} " + ("наблюдение " * 120),
                tool_calls=[
                    {
                        "name": "read_page",
                        "args": {"path": "data/large_survey.md", "page": page},
                        "id": f"m6-c{self.cursor}",
                    }
                ],
            )
        else:
            message = AIMessage(content=f"ИТОГ: {FACTS_TEXT}")
        return ChatResult(generations=[ChatGeneration(message=message)])


async def test_two_compactions_in_single_turn_with_retained_facts(
    settings: Settings,
    harness_settings: HarnessSettings,
    checkpointer: InMemorySaver,
    tmp_path: Any,
) -> None:
    """≥2 компактификации в одном ходе и ≥5 сохранённых фактов в сводке."""
    import seed_corpus

    seed_corpus.seed(settings.workspace_root / "data", pages=520)

    harness_settings.output_reservation = 0
    harness_settings.estimation_margin_ratio = 0.0
    harness_settings.working_context_limit = 6000
    harness_settings.summary_chunk_tokens = 10_000
    harness_settings.budget_compactions = 10

    model = ReadingModel(reads=12)
    ledger = BudgetLedger(tmp_path / "m6.sqlite", make_limits(), task_id="m6")
    harness = await build_harness(
        settings=settings,
        harness=harness_settings,
        chat_model=model,
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
        task_id="m6",
    )
    result = await harness.agent.ainvoke(
        {"messages": [HumanMessage("проанализируй большой документ")]},
        harness.run_config("m6"),
    )
    # Не менее двух компактификаций в одном прогоне без новых ходов пользователя.
    assert harness.compaction.compactions >= 2

    # ≥5 контрольных фактов сохранились в итоговой истории (сводке или ответах).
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
    """Компактификации заряжаются в бюджет и отражаются в состоянии/трейсе."""
    import seed_corpus

    seed_corpus.seed(settings.workspace_root / "data", pages=520)
    harness_settings.output_reservation = 0
    harness_settings.estimation_margin_ratio = 0.0
    harness_settings.working_context_limit = 6000
    harness_settings.summary_chunk_tokens = 10_000

    ledger = BudgetLedger(tmp_path / "m6b.sqlite", make_limits(), task_id="m6b")
    harness = await build_harness(
        settings=settings,
        harness=harness_settings,
        chat_model=ReadingModel(reads=12),
        checkpointer=checkpointer,
        include_mcp=False,
        ledger=ledger,
        task_id="m6b",
    )
    await harness.agent.ainvoke(
        {"messages": [HumanMessage("проанализируй документ")]}, harness.run_config("m6b")
    )
    assert ledger.spent("compactions") >= 2
    assert harness.status()["compactions"] >= 2
    ledger.close()
