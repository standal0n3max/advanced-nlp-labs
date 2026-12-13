"""Shared Lab 02 test helpers: a deterministic fake LLM and limits.

`ScriptedModel` is a `BaseChatModel` that returns pre-scripted messages in order. It
lets tests exercise the real LangGraph graph, middleware, and budget without a network
or an API key.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from anlp_harness.budgets import BUDGET_KINDS, BudgetKind

# Test limits: every kind is generous and overridden explicitly.
TEST_LIMIT = 1_000_000


def make_limits(**overrides: int) -> dict[BudgetKind, int]:
    """Build a limits dict for a test: every kind at `TEST_LIMIT`, then the overrides."""
    base: dict[BudgetKind, int] = {kind: TEST_LIMIT for kind in BUDGET_KINDS}
    for kind, value in overrides.items():
        base[kind] = value  # type: ignore[index]
    return base


class ScriptedModel(BaseChatModel):
    """A model that returns pre-scripted messages in order."""

    replies: list[BaseMessage]
    cursor: int = 0
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-harness-model"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> BaseChatModel:
        """Ignore tool binding (the model already knows what to call)."""
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        if self.cursor >= len(self.replies):
            raise AssertionError("Unexpected model call: the scenario is exhausted")
        message = self.replies[self.cursor]
        self.cursor += 1
        self.calls += 1
        return ChatResult(generations=[ChatGeneration(message=message)])


def tool_call(name: str, args: dict[str, Any], call_id: str = "call-1") -> AIMessage:
    """A model message with a tool call."""
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])
