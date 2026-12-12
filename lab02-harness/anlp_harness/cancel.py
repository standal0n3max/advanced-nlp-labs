"""Отмена и дедлайн задачи: остановка старта новых шагов.

Модель отмены (ТЗ Lab 02, раздел «Time, retries and cancellation»):
- `CancellationToken` — флаг отмены, который ставится извне (CLI `cancel`) или
  срабатывает по `TASK_DEADLINE` (абсолютное время);
- отменяемыми считаются операции **между шагами**: новый model/tool call не
  стартует, если токен отменён или дедлайн истёк;
- LLM/HTTP-запросы прерываются по таймауту, но не всегда мгновенно — список
  отменяемых операций документируется в README.

`CancellationToken` не наследуется ни от чего: это простая обёртка над `threading.Event`
плюс дедлайн. Состояние (статус + причина) хранится здесь же.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from beartype import beartype

# Причины остановки.
CancelReason = str


@dataclass
class CancellationToken:
    """Флаг отмены + дедлайн задачи.

    Потокобезопасен: CLI может отменить задачу из другого потока.
    """

    deadline: datetime | None = None
    _event: threading.Event = field(default_factory=threading.Event)
    reason: CancelReason = ""

    @beartype
    def cancel(self, reason: str = "cancelled by user") -> None:
        """Поставить флаг отмены с причиной."""
        if not self._event.is_set():
            self.reason = reason
        self._event.set()

    @beartype
    def is_cancelled(self) -> bool:
        """Отменено ли (в том числе по дедлайну)."""
        if self._event.is_set():
            return True
        if self.deadline is not None and datetime.now(UTC) >= self.deadline:
            self.reason = "task deadline exceeded"
            self._event.set()
            return True
        return False

    @beartype
    def cancel_reason(self) -> str:
        """Причина остановки (пусто, если не отменено)."""
        if self.is_cancelled():
            return self.reason or "cancelled"
        return ""

    @beartype
    def remaining_seconds(self) -> float | None:
        """Сколько секунд до дедлайна (`None`, если дедлайна нет)."""
        if self.deadline is None:
            return None
        return max(0.0, (self.deadline - datetime.now(UTC)).total_seconds())


@beartype
def token_from_deadline(seconds: float | int) -> CancellationToken:
    """Создать токен с дедлайном через `seconds` секунд (`0` — без дедлайна)."""
    if seconds <= 0:
        return CancellationToken()
    return CancellationToken(deadline=datetime.now(UTC) + timedelta(seconds=seconds))
