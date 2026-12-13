"""Task cancellation and deadline: stop starting new steps.

Cancellation model:
- `CancellationToken` is a cancel flag set from outside (CLI `cancel`) or triggered
  by `TASK_DEADLINE` (an absolute time);
- operations **between steps** are the cancellable ones: a new model/tool call does
  not start if the token is cancelled or the deadline has passed;
- LLM/HTTP requests are interrupted on timeout, but not always instantly; the list
  of cancellable operations is documented in the README.

`CancellationToken` inherits from nothing: it is a simple wrapper over
`threading.Event` plus a deadline. The state (status + reason) lives here too.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from beartype import beartype

# Stop reasons.
CancelReason = str


@dataclass
class CancellationToken:
    """Cancel flag + task deadline.

    Thread-safe: the CLI may cancel the task from another thread.
    """

    deadline: datetime | None = None
    _event: threading.Event = field(default_factory=threading.Event)
    reason: CancelReason = ""

    @beartype
    def cancel(self, reason: str = "cancelled by user") -> None:
        """Set the cancel flag with a reason."""
        if not self._event.is_set():
            self.reason = reason
        self._event.set()

    @beartype
    def is_cancelled(self) -> bool:
        """Whether it is cancelled (including by deadline)."""
        if self._event.is_set():
            return True
        if self.deadline is not None and datetime.now(UTC) >= self.deadline:
            self.reason = "task deadline exceeded"
            self._event.set()
            return True
        return False

    @beartype
    def cancel_reason(self) -> str:
        """The stop reason (empty if not cancelled)."""
        if self.is_cancelled():
            return self.reason or "cancelled"
        return ""

    @beartype
    def remaining_seconds(self) -> float | None:
        """Seconds until the deadline (`None` if there is no deadline)."""
        if self.deadline is None:
            return None
        return max(0.0, (self.deadline - datetime.now(UTC)).total_seconds())


@beartype
def token_from_deadline(seconds: float | int) -> CancellationToken:
    """Create a token with a deadline `seconds` from now (`0` means no deadline)."""
    if seconds <= 0:
        return CancellationToken()
    return CancellationToken(deadline=datetime.now(UTC) + timedelta(seconds=seconds))
