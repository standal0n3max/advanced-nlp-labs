"""Lab 03 test helpers: deterministic fake LLMs for the delegation and coverage tests.

`ScriptedModel` — a model that yields preset messages in order (as in Lab 02).

`DispatchModel` — a model that selects a reply queue by the system prompt: each agent
(main/deep/exhaustive) has its own prompt, so one instance can serve the graph together
with nested subagents without mixing scenarios. The model also records the contexts it
receives (`seen`), which lets a test verify the separate-context property of delegation.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult


class ScriptedModel(BaseChatModel):
    """A model that yields preset messages in order."""

    replies: list[BaseMessage]
    cursor: int = 0
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-lab03-model"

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


class DispatchModel(BaseChatModel):
    """A model with per-agent reply queues keyed by a system-prompt marker."""

    routes: dict[str, list[BaseMessage]]
    cursors: dict[str, int] = {}
    seen: list[list[str]] = []
    calls: dict[str, int] = {}

    @property
    def _llm_type(self) -> str:
        return "dispatch-lab03-model"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> BaseChatModel:
        """Ignore tool binding."""
        return self

    def _route(self, messages: list[BaseMessage]) -> str:
        """Identify the agent from the system prompt among the messages."""
        joined = "\n".join(
            message.content if isinstance(message.content, str) else str(message.content)
            for message in messages
        )
        for key in self.routes:
            if key in joined:
                return key
        raise AssertionError(f"Could not identify the agent from the prompt: {joined[:200]}")

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        key = self._route(messages)
        self.seen.append(
            [
                message.content if isinstance(message.content, str) else str(message.content)
                for message in messages
            ]
        )
        self.calls[key] = self.calls.get(key, 0) + 1
        cursor = self.cursors.get(key, 0)
        queue = self.routes[key]
        if cursor >= len(queue):
            raise AssertionError(f"Scenario exhausted for the agent: {key}")
        self.cursors[key] = cursor + 1
        return ChatResult(generations=[ChatGeneration(message=queue[cursor])])


def tool_call(name: str, args: dict[str, Any], call_id: str = "call-1") -> AIMessage:
    """A model message with a tool call."""
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


__all__ = ["DispatchModel", "ScriptedModel", "tool_call"]
