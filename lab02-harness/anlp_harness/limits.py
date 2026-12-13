"""Tool output control: per-result limit and per-step aggregate.

We wrap file, web, and MCP tools. If a result exceeds the limit, we save the full
output to an artifact and return the model a bounded excerpt + `artifact_id` + how to
read the rest. The aggregate of a step's results is also bounded: even if each result
fits on its own, their sum must not overflow the model input.

`OutputGuard` is middleware (`awrap_tool_call`). The full output is not lost — it is
available through `read_artifact`.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, cast

from beartype import beartype
from langchain.agents.middleware import AgentMiddleware, ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.types import Command

from anlp_harness.artifacts import ArtifactStore


def _text_of(content: Any) -> str:
    """Coerce the content of a ToolMessage to a string."""
    if isinstance(content, str):
        return content
    return json.dumps(content, ensure_ascii=False, default=str)


@beartype
def _tool_name(request: ToolCallRequest) -> str:
    """The tool name from the request (or `tool` by default)."""
    return str(request.tool_call.get("name", "tool"))


class OutputGuard(AgentMiddleware):
    """Middleware: bounds the result size and the per-step aggregate.

    - `max_result_chars` is the maximum characters per single tool result;
    - `max_step_chars` is the maximum total characters of one model step's results.

    Large results go to an artifact; the model receives an excerpt + a reference.
    The aggregate also counts MCP tools (they pass through the same hook).
    """

    def __init__(
        self,
        artifacts: ArtifactStore,
        *,
        max_result_chars: int,
        max_step_chars: int,
    ) -> None:
        self.artifacts = artifacts
        self.max_result_chars = max_result_chars
        self.max_step_chars = max_step_chars
        self._step_output_chars = 0

    @beartype
    def reset_step(self) -> None:
        """Reset the step aggregate (called from `before_model`)."""
        self._step_output_chars = 0

    def _bound(self, name: str, text: str) -> str:
        """Bound the result: on overflow, save it to an artifact."""
        if len(text) <= self.max_result_chars:
            return text
        artifact = self.artifacts.save(text, source_tool=name)
        excerpt = text[: self.max_result_chars]
        payload: dict[str, Any] = {
            "truncated": True,
            "note": "Full output saved to an artifact; read it with read_artifact.",
            "artifact_id": artifact.artifact_id,
            "bytes": artifact.bytes,
            "sha256": artifact.sha256,
            "excerpt": excerpt,
        }
        return json.dumps(payload, ensure_ascii=False)

    def _bound_aggregate(self, name: str, text: str) -> str:
        """Account for the step aggregate; on overflow, truncate and mark it."""
        self._step_output_chars += len(text)
        if self._step_output_chars <= self.max_step_chars:
            return text
        artifact = self.artifacts.save(text, source_tool=f"{name}:step-aggregate")
        payload: dict[str, Any] = {
            "truncated": True,
            "reason": "aggregate_step_limit",
            "note": (
                "The step's output aggregate exceeded the limit; the full result is in an artifact."
            ),
            "artifact_id": artifact.artifact_id,
            "step_output_chars": self._step_output_chars,
            "max_step_chars": self.max_step_chars,
        }
        return json.dumps(payload, ensure_ascii=False)

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        """Synchronous wrapper (not used in the async graph)."""
        result = handler(request)
        return self.apply_limits(_tool_name(request), result)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """Asynchronous wrapper: bound the result and the step aggregate."""
        result = await handler(request)
        return self.apply_limits(_tool_name(request), result)

    @beartype
    def apply_limits(
        self, name: str, result: ToolMessage | Command[Any]
    ) -> ToolMessage | Command[Any]:
        """Apply the limits to the result of tool `name`."""
        if isinstance(result, ToolMessage):
            text = _text_of(result.content)
            bounded = self._bound_aggregate(name, self._bound(name, text))
            if bounded == text:
                return result
            return result.model_copy(update={"content": bounded})
        # Command (for example, a subagent task): bound the ToolMessage inside the update.
        update = result.update
        if isinstance(update, Mapping):
            new_update: dict[str, Any] = dict(cast("Mapping[str, Any]", update))
            messages = new_update.get("messages", [])
            if isinstance(messages, list):
                typed_messages = cast("list[object]", messages)
                new_messages: list[Any] = []
                for message in typed_messages:
                    if isinstance(message, ToolMessage):
                        text = _text_of(message.content)
                        bounded = self._bound_aggregate(name, self._bound(name, text))
                        new_messages.append(
                            message
                            if bounded == text
                            else message.model_copy(update={"content": bounded})
                        )
                    else:
                        new_messages.append(message)
                new_update["messages"] = new_messages
                return Command(update=new_update)
        return result
