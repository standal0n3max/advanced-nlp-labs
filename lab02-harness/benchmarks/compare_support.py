"""Вспомогательный fake-LLM для `benchmarks/compare.py` (режим `--fake`).

Детерминированная модель: сначала вызывает `read_range` (выборочное чтение
большого документа), затем отдаёт итоговый ответ с контрольными фактами. Одинакова
для baseline и harness, чтобы сравнение было честным.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

ANSWER = (
    "Обзор: FACT-BEGIN (начало), FACT-MIDDLE (середина), FACT-END (конец). "
    "Ограничения: LIMIT на бюджет и корень задачи. Полный вывод доступен по "
    "artifact_id. Спорное утверждение: универсально лучшего метода нет."
)


class BenchModel(BaseChatModel):
    """Модель: один вызов read_range, затем финальный ответ с фактами."""

    cursor: int = 0

    @property
    def _llm_type(self) -> str:
        return "bench-fake-model"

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
    """Собрать детерминированную модель для бенчмарка."""
    return BenchModel()
