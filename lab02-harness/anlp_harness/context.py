"""Input size estimation and working-context-window checks.

Before every model call we estimate the full input:
`messages + system prompt + skills metadata/text + tool schemas + output_reservation
+ margin`. We compare it against the working window `working_context_limit` (below
the model's actual window). It is the working window, not the actual one, that
triggers the compaction hook.

There is no middleware here: only pure estimation functions, so that both
`CompactionMiddleware` and the budget middleware and the tests can reuse them.
"""

from __future__ import annotations

from collections.abc import Sequence

from beartype import beartype
from langchain_core.messages import BaseMessage
from langchain_core.tools import BaseTool

from anlp_harness.tokens import estimate_input_tokens


class ContextOverflowError(RuntimeError):
    """The input does not fit the working window even after an attempt to shrink it."""

    def __init__(self, estimated: int, limit: int) -> None:
        self.estimated = estimated
        self.limit = limit
        super().__init__(
            f"estimated input of {estimated} tokens exceeds the working window {limit}"
        )


@beartype
def estimate_request_tokens(
    *,
    messages: Sequence[BaseMessage],
    system_prompt: str,
    skills_text: str = "",
    tools: Sequence[BaseTool] = (),
    output_reservation: int = 0,
    margin_ratio: float = 0.0,
) -> int:
    """Full token estimate of one model request (see `tokens.estimate_input_tokens`)."""
    return estimate_input_tokens(
        messages=messages,
        system_prompt=system_prompt,
        skills_text=skills_text,
        tools=tools,
        output_reservation=output_reservation,
        margin_ratio=margin_ratio,
    )


@beartype
def fits_working_window(
    *,
    estimated_tokens: int,
    working_context_limit: int,
) -> bool:
    """Whether the input estimate fits the working window."""
    return estimated_tokens <= working_context_limit


@beartype
def needs_compaction(
    *,
    messages: Sequence[BaseMessage],
    system_prompt: str,
    skills_text: str,
    tools: Sequence[BaseTool],
    working_context_limit: int,
    output_reservation: int,
    margin_ratio: float,
) -> bool:
    """Whether compaction is needed before the model call."""
    estimated = estimate_request_tokens(
        messages=messages,
        system_prompt=system_prompt,
        skills_text=skills_text,
        tools=tools,
        output_reservation=output_reservation,
        margin_ratio=margin_ratio,
    )
    return not fits_working_window(
        estimated_tokens=estimated, working_context_limit=working_context_limit
    )


@beartype
def context_report(
    *,
    messages: Sequence[BaseMessage],
    system_prompt: str,
    skills_text: str,
    tools: Sequence[BaseTool],
    working_context_limit: int,
    output_reservation: int,
    margin_ratio: float,
) -> dict[str, int | bool]:
    """A diagnostic context report (for logs and traces)."""
    estimated = estimate_request_tokens(
        messages=messages,
        system_prompt=system_prompt,
        skills_text=skills_text,
        tools=tools,
        output_reservation=output_reservation,
        margin_ratio=margin_ratio,
    )
    return {
        "estimated_input_tokens": estimated,
        "working_context_limit": working_context_limit,
        "output_reservation": output_reservation,
        "fits": fits_working_window(
            estimated_tokens=estimated, working_context_limit=working_context_limit
        ),
    }
