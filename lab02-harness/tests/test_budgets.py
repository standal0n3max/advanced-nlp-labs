"""Budget tests: reserve/reconcile, stop on exhaustion, restart does not reset."""

from __future__ import annotations

from pathlib import Path
from typing import cast

from anlp_harness.budgets import BUDGET_KINDS, BudgetKind, BudgetLedger


def _limits(**overrides: int) -> dict[BudgetKind, int]:
    """Limits for a test: every kind at 10, overridable explicitly."""
    base: dict[BudgetKind, int] = {kind: 10 for kind in BUDGET_KINDS}
    for kind, value in overrides.items():
        base[cast("BudgetKind", kind)] = value
    return base


def test_reserve_reconcile(tmp_path: Path) -> None:
    """A reserve holds budget; reconcile replaces it with the actual spend."""
    ledger = BudgetLedger(tmp_path / "b.sqlite", _limits(llm_input_tokens=100))
    assert ledger.reserve("llm_input_tokens", 40) is True
    assert ledger.remaining("llm_input_tokens") == 60
    assert ledger.reserved("llm_input_tokens") == 40
    assert ledger.spent("llm_input_tokens") == 0
    ledger.reconcile("llm_input_tokens", 25)
    assert ledger.spent("llm_input_tokens") == 25
    assert ledger.reserved("llm_input_tokens") == 0
    assert ledger.remaining("llm_input_tokens") == 75
    ledger.close()


def test_reserve_rejects_oversized(tmp_path: Path) -> None:
    """A reserve larger than the remainder is rejected and does not change the spend."""
    ledger = BudgetLedger(tmp_path / "b.sqlite", _limits(llm_input_tokens=50))
    assert ledger.reserve("llm_input_tokens", 51) is False
    assert ledger.spent("llm_input_tokens") == 0
    assert ledger.reserved("llm_input_tokens") == 0
    assert ledger.remaining("llm_input_tokens") == 50
    ledger.close()


def test_charge_counts_and_stops(tmp_path: Path) -> None:
    """The counter is drawn down to zero, then `charge` returns False."""
    ledger = BudgetLedger(tmp_path / "b.sqlite", _limits(steps=3))
    assert [ledger.charge("steps") for _ in range(4)] == [True, True, True, False]
    assert ledger.spent("steps") == 3
    ledger.close()


def test_restart_preserves_spending(tmp_path: Path) -> None:
    """A new instance on the same file sees the accumulated spend (restart)."""
    path = tmp_path / "b.sqlite"
    first = BudgetLedger(path, _limits(tool_calls=10))
    assert first.charge("tool_calls", 4) is True
    first.close()

    second = BudgetLedger(path, _limits(tool_calls=10))
    assert second.spent("tool_calls") == 4
    assert second.remaining("tool_calls") == 6
    second.close()


def test_raise_limits_keeps_spending(tmp_path: Path) -> None:
    """The `limits` CLI raises a limit without resetting the accumulated spend."""
    ledger = BudgetLedger(tmp_path / "b.sqlite", _limits(llm_output_tokens=10))
    ledger.charge("llm_output_tokens", 8)
    snapshot = ledger.raise_limits({"llm_output_tokens": 100})
    assert snapshot["llm_output_tokens"]["spent"] == 8
    assert snapshot["llm_output_tokens"]["limit"] == 100
    assert snapshot["llm_output_tokens"]["remaining"] == 92
    ledger.close()


def test_raise_limits_ignores_lowering(tmp_path: Path) -> None:
    """Lowering a limit is ignored (already-spent budget cannot be "lost")."""
    ledger = BudgetLedger(tmp_path / "b.sqlite", _limits(steps=50))
    ledger.charge("steps", 20)
    snapshot = ledger.raise_limits({"steps": 5})
    assert snapshot["steps"]["limit"] == 50
    ledger.close()
