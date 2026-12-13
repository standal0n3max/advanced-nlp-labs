"""Write run traces to JSONL: turns, tool calls, and graph transitions.

Traces are a required submission artifact: every scenario must be reproducible,
and secrets never reach the traces.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from beartype import beartype


class Tracer:
    """Writes the events of one run to a dedicated JSONL file."""

    def __init__(self, directory: Path, *, run_id: str | None = None, label: str = "run") -> None:
        self.run_id = run_id or uuid4().hex
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / f"{label}-{self.run_id}.jsonl"

    @beartype
    def event(self, kind: str, **payload: Any) -> None:
        """Append a single trace event."""
        record: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(),
            "run_id": self.run_id,
            "kind": kind,
            **payload,
        }
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    @beartype
    def message(self, role: str, content: str) -> None:
        """Record a conversation message."""
        self.event("message", role=role, content=content)

    @beartype
    def tool_call(self, name: str, args: dict[str, Any], call_id: str) -> None:
        """Record a tool call."""
        self.event("tool_call", name=name, args=args, call_id=call_id)

    @beartype
    def tool_result(self, name: str, call_id: str, result: str) -> None:
        """Record a tool result (truncated)."""
        self.event("tool_result", name=name, call_id=call_id, result=result[:2000])

    @beartype
    def graph_transition(self, node: str) -> None:
        """Record a transition through a graph node."""
        self.event("graph", node=node)
