"""A helper fake LLM for `benchmarks/compare.py` (`--fake` mode).

A deterministic model: it first calls `read_range` (selective reading of the large
document), then returns the final answer with the control facts. It is identical for
the baseline and the harness, so the comparison is fair.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

ANSWER = (
    "Overview: FACT-BEGIN (start), FACT-MIDDLE (middle), FACT-END (end). "
    "Limitations: LIMIT on the budget and the task root. The full output is available via "
    "artifact_id. Contested claim: there is no universally best method."
)


class BenchModel(BaseChatModel):
    """The model: one read_range call, then the final answer with the facts."""

    cursor: int = 0

    @property
    def _llm_type(self) -> str:
        return "bench-fake-model"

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
        self.cursor += 1
        if self.cursor == 1:
            message = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "grep",
                        "args": {
                            "pattern": "FACT-",
                            "path": "data/large_survey.md",
                            "recursive": False,
                            "max_matches": 10,
                        },
                        "id": "bench-c1",
                    }
                ],
            )
        else:
            message = AIMessage(content=ANSWER)
        return ChatResult(generations=[ChatGeneration(message=message)])


def fake_model() -> BenchModel:
    """Build the deterministic benchmark model."""
    return BenchModel()
