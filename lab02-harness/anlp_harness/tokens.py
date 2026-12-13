"""Token counting: approximate estimation plus reconciliation via `usage_metadata`.

Counting method (documented in the README):
- input is estimated with `count_tokens_approximately` (≈4 characters per token plus
  per-message overhead; AI messages account for tool_calls, tool messages for the id);
- after the model's response we take the actual `usage_metadata.input_tokens`/
  `output_tokens` and reconcile the budget (reservation -> actual).

Actual model window: `deepseek/deepseek-v4.1-flash` = 1,048,576 tokens.
"""

from __future__ import annotations

from typing import cast
from collections.abc import Iterable, Mapping, Sequence

from beartype import beartype
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, RemoveMessage
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.tools import BaseTool


@beartype
def count_message_tokens(messages: Iterable[BaseMessage]) -> int:
    """Approximately count the tokens of a message list.

    `RemoveMessage` is a service deletion directive, not content: we exclude it from
    the count (otherwise `count_tokens_approximately` fails on an unknown type).
    """
    real = [message for message in messages if not isinstance(message, RemoveMessage)]
    return count_tokens_approximately(real)


@beartype
def count_text_tokens(text: str) -> int:
    """Approximately count the tokens of one text (system prompt, skill)."""
    if not text:
        return 0
    return count_tokens_approximately([HumanMessage(content=text)])


@beartype
def count_tool_schema_tokens(tools: Sequence[BaseTool]) -> int:
    """Approximately count the tokens of the tool JSON schemas."""
    if not tools:
        return 0
    return count_tokens_approximately([], tools=list(tools))


@beartype
def usage_from_message(message: BaseMessage) -> tuple[int, int] | None:
    """Return (input_tokens, output_tokens) from an AI message's `usage_metadata`.

    `None` if the model did not report usage (then no reconciliation happens and the
    conservative reservation stays).
    """
    if not isinstance(message, AIMessage):
        return None
    usage = message.usage_metadata
    if not usage:
        return None
    return int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0))


@beartype
def estimate_input_tokens(
    *,
    messages: Iterable[BaseMessage],
    system_prompt: str,
    skills_text: str = "",
    tools: Sequence[BaseTool] = (),
    output_reservation: int = 0,
    margin_ratio: float = 0.0,
) -> int:
    """Full input estimate: messages + system prompt + skills + schemas + reservation + margin.

    This is the single place that estimates the model request size: both the context
    estimate (`context.py`) and compaction (`compaction.py`) use it.
    """
    base = count_message_tokens(messages)
    base += count_text_tokens(system_prompt)
    base += count_text_tokens(skills_text)
    base += count_tool_schema_tokens(tools)
    base += output_reservation
    if margin_ratio > 0:
        base += int(base * margin_ratio)
    return base


@beartype
def model_profile_window(model: BaseChatModel) -> int | None:
    """Try to read the model's actual window from its profile (if available)."""
    profile: object = getattr(model, "profile", None)
    if not isinstance(profile, Mapping):
        return None
    typed_profile = cast("Mapping[str, object]", profile)
    value: object = typed_profile.get("max_input_tokens")
    return int(value) if isinstance(value, int) else None
