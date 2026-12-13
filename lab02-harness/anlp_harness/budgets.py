"""Task budgets: reserve before a call, reconcile on actuals, persist to SQLite.

Guarantees:
- **reserve before a call** (`reserve`): we do not start a call that does not fit;
- **reconcile after** (`reconcile`): we replace the reservation with the actual spend
  from `usage_metadata`;
- **persist to SQLite**: a process restart does not reset accumulated spend;
- **raise limits** (`raise_limits`): the CLI `limits` command explicitly raises a
  limit, but accumulated spend is preserved.

Spend kinds: `llm_input_tokens`, `llm_output_tokens`, `steps`, `tool_calls`,
`web_searches`, `web_fetches`, `compactions`.

The data model is three tables: `usage` (actual spend), `reserved` (active
reservations), and `limits` (the limit per kind). Remaining = limit − spend −
reservation. A reservation is made before a call; `reconcile` clears the reservation
and records the actual. `charge` is the atomic "reserve + actual" operation for
counters (steps, tool calls, web).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Literal

from beartype import beartype

# Spend kinds.
BudgetKind = Literal[
    "llm_input_tokens",
    "llm_output_tokens",
    "steps",
    "tool_calls",
    "web_searches",
    "web_fetches",
    "compactions",
]

BUDGET_KINDS: tuple[BudgetKind, ...] = (
    "llm_input_tokens",
    "llm_output_tokens",
    "steps",
    "tool_calls",
    "web_searches",
    "web_fetches",
    "compactions",
)


class BudgetLedger:
    """Persistent per-task budget accounting in SQLite.

    An instance is bound to one SQLite file and `task_id`. Spend, reservations, and
    limits are stored separately and are not reset when the object is recreated (a
    process restart).
    """

    def __init__(
        self,
        db_path: Path,
        limits: dict[BudgetKind, int],
        *,
        task_id: str = "default",
    ) -> None:
        self.db_path = db_path
        self.task_id = task_id
        db_path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: LangGraph nodes run in a worker thread while the
        # ledger is created in the main one. isolation_level=None (autocommit)
        # removes the shared transaction: parallel operations write one statement each.
        self._conn = sqlite3.connect(
            str(db_path), check_same_thread=False, isolation_level=None
        )
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._init_schema()
        self._seed_limits(limits)

    def _init_schema(self) -> None:
        """Create the usage, reserved, and limits tables (idempotent)."""
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS usage (
                task_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                spent INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (task_id, kind)
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS reserved (
                task_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                amount INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (task_id, kind)
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS limits (
                task_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                limit_value INTEGER NOT NULL,
                PRIMARY KEY (task_id, kind)
            )
            """
        )
        self._conn.commit()

    def _seed_limits(self, limits: dict[BudgetKind, int]) -> None:
        """Write the limits if they do not exist yet (existing ones are NOT overwritten)."""
        for kind, value in limits.items():
            self._conn.execute(
                "INSERT OR IGNORE INTO limits(task_id, kind, limit_value) VALUES (?, ?, ?)",
                (self.task_id, kind, int(value)),
            )
        self._conn.commit()

    # --- reads ---

    @beartype
    def spent(self, kind: BudgetKind) -> int:
        """Actual spend for a kind (excluding active reservations)."""
        row = self._conn.execute(
            "SELECT spent FROM usage WHERE task_id = ? AND kind = ?",
            (self.task_id, kind),
        ).fetchone()
        return int(row[0]) if row else 0

    @beartype
    def reserved(self, kind: BudgetKind) -> int:
        """Sum of active reservations for a kind."""
        row = self._conn.execute(
            "SELECT amount FROM reserved WHERE task_id = ? AND kind = ?",
            (self.task_id, kind),
        ).fetchone()
        return int(row[0]) if row else 0

    @beartype
    def limit(self, kind: BudgetKind) -> int:
        """The current limit for a kind."""
        row = self._conn.execute(
            "SELECT limit_value FROM limits WHERE task_id = ? AND kind = ?",
            (self.task_id, kind),
        ).fetchone()
        return int(row[0]) if row else 0

    @beartype
    def remaining(self, kind: BudgetKind) -> int:
        """Remaining for a kind: limit − spend − reservation."""
        return self.limit(kind) - self.spent(kind) - self.reserved(kind)

    @beartype
    def snapshot(self) -> dict[str, dict[str, int]]:
        """Budget snapshot: limit, spend, reservation, and remaining per kind."""
        result: dict[str, dict[str, int]] = {}
        for kind in BUDGET_KINDS:
            result[kind] = {
                "limit": self.limit(kind),
                "spent": self.spent(kind),
                "reserved": self.reserved(kind),
                "remaining": self.remaining(kind),
            }
        return result

    # --- writes ---

    @beartype
    def reserve(self, kind: BudgetKind, amount: int) -> bool:
        """Reserve `amount` before a call. `False` if it does not fit."""
        if amount < 0:
            raise ValueError("amount cannot be negative")
        if amount == 0:
            return True
        if self.remaining(kind) < amount:
            return False
        self._set_reserved(kind, self.reserved(kind) + amount)
        return True

    @beartype
    def reconcile(self, kind: BudgetKind, actual: int) -> None:
        """Clear the reservation for a kind and record the actual spend from `usage_metadata`."""
        if actual < 0:
            raise ValueError("actual cannot be negative")
        self._set_reserved(kind, 0)
        self._add_spent(kind, actual)

    @beartype
    def charge(self, kind: BudgetKind, amount: int = 1) -> bool:
        """Atomically charge `amount` (for counters). `False` if it does not fit."""
        if amount < 0:
            raise ValueError("amount cannot be negative")
        if self.remaining(kind) < amount:
            return False
        self._add_spent(kind, amount)
        return True

    def _add_spent(self, kind: BudgetKind, delta: int) -> None:
        """Add spend for a kind and commit the transaction."""
        self._conn.execute(
            """
            INSERT INTO usage(task_id, kind, spent) VALUES (?, ?, ?)
            ON CONFLICT(task_id, kind) DO UPDATE SET spent = spent + excluded.spent
            """,
            (self.task_id, kind, delta),
        )
        self._conn.commit()

    def _set_reserved(self, kind: BudgetKind, amount: int) -> None:
        """Set the active reservation amount for a kind."""
        self._conn.execute(
            """
            INSERT INTO reserved(task_id, kind, amount) VALUES (?, ?, ?)
            ON CONFLICT(task_id, kind) DO UPDATE SET amount = excluded.amount
            """,
            (self.task_id, kind, amount),
        )
        self._conn.commit()

    @beartype
    def raise_limits(self, new_limits: dict[BudgetKind, int]) -> dict[str, dict[str, int]]:
        """Explicitly raise limits (CLI `limits`) WITHOUT resetting accumulated spend.

        A limit can only be raised: a lowering attempt is ignored, so already-spent
        budget is never accidentally "lost".
        """
        for kind, value in new_limits.items():
            if int(value) > self.limit(kind):
                self._conn.execute(
                    """
                    INSERT INTO limits(task_id, kind, limit_value) VALUES (?, ?, ?)
                    ON CONFLICT(task_id, kind) DO UPDATE SET limit_value = excluded.limit_value
                    """,
                    (self.task_id, kind, int(value)),
                )
        self._conn.commit()
        return self.snapshot()

    @beartype
    def close(self) -> None:
        """Close the SQLite connection."""
        self._conn.close()
