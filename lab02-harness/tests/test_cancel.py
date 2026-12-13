"""Tests for task cancellation and deadline."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from anlp_harness.cancel import CancellationToken, token_from_deadline


def test_token_starts_active() -> None:
    """A new token is not cancelled and has no reason."""
    token = CancellationToken()
    assert token.is_cancelled() is False
    assert token.cancel_reason() == ""
    assert token.remaining_seconds() is None


def test_cancel_sets_reason() -> None:
    """Cancel sets the flag and keeps the reason."""
    token = CancellationToken()
    token.cancel("user pressed cancel")
    assert token.is_cancelled() is True
    assert token.cancel_reason() == "user pressed cancel"


def test_cancel_is_idempotent() -> None:
    """A second cancel does not overwrite the first reason."""
    token = CancellationToken()
    token.cancel("first")
    token.cancel("second")
    assert token.cancel_reason() == "first"


def test_deadline_triggers_cancel() -> None:
    """An elapsed deadline counts as a cancel with a deadline reason."""
    past = datetime.now(UTC) - timedelta(seconds=1)
    token = CancellationToken(deadline=past)
    assert token.is_cancelled() is True
    assert token.cancel_reason() == "task deadline exceeded"


def test_future_deadline_not_cancelled() -> None:
    """A future deadline does not cancel and reports the remaining time."""
    token = CancellationToken(deadline=datetime.now(UTC) + timedelta(seconds=60))
    assert token.is_cancelled() is False
    remaining = token.remaining_seconds()
    assert remaining is not None
    assert 0 < remaining <= 60


def test_token_from_deadline_zero_means_none() -> None:
    """`TASK_DEADLINE=0` — no deadline."""
    assert token_from_deadline(0).deadline is None
    assert token_from_deadline(-5).deadline is None


def test_token_from_deadline_positive() -> None:
    """A positive deadline creates a token with a time."""
    token = token_from_deadline(30)
    assert token.deadline is not None
