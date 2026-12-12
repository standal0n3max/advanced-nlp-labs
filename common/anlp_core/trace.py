"""Запись трейсов прогонов в JSONL: ходы, вызовы инструментов, переходы графа.

Трейсы — обязательный артефакт сдачи: каждый сценарий должен быть воспроизводим,
а секреты в трейсы не попадают.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from beartype import beartype


class Tracer:
    """Пишет события одного прогона в отдельный JSONL-файл."""

    def __init__(self, directory: Path, *, run_id: str | None = None, label: str = "run") -> None:
        self.run_id = run_id or uuid4().hex
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / f"{label}-{self.run_id}.jsonl"

    @beartype
    def event(self, kind: str, **payload: Any) -> None:
        """Добавить одно событие трейса."""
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
        """Записать сообщение диалога."""
        self.event("message", role=role, content=content)

    @beartype
    def tool_call(self, name: str, args: dict[str, Any], call_id: str) -> None:
        """Записать вызов инструмента."""
        self.event("tool_call", name=name, args=args, call_id=call_id)

    @beartype
    def tool_result(self, name: str, call_id: str, result: str) -> None:
        """Записать результат инструмента (обрезанный)."""
        self.event("tool_result", name=name, call_id=call_id, result=result[:2000])

    @beartype
    def graph_transition(self, node: str) -> None:
        """Записать переход по узлу графа."""
        self.event("graph", node=node)
