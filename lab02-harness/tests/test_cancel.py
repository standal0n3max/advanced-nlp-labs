"""Тесты отмены и дедлайна задачи."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from anlp_harness.cancel import CancellationToken, token_from_deadline


def test_token_starts_active() -> None:
    """Новый токен не отменён и без причины."""
    token = CancellationToken()
    assert token.is_cancelled() is False
    assert token.cancel_reason() == ""
    assert token.remaining_seconds() is None


def test_cancel_sets_reason() -> None:
    """Отмена ставит флаг и сохраняет причину."""
    token = CancellationToken()
    token.cancel("пользователь нажал cancel")
    assert token.is_cancelled() is True
    assert token.cancel_reason() == "пользователь нажал cancel"


def test_cancel_is_idempotent() -> None:
    """Повторная отмена не перезаписывает первую причину."""
    token = CancellationToken()
    token.cancel("первая")
    token.cancel("вторая")
    assert token.cancel_reason() == "первая"


def test_deadline_triggers_cancel() -> None:
    """Истёкший дедлайн считается отменой с причиной про дедлайн."""
    past = datetime.now(UTC) - timedelta(seconds=1)
    token = CancellationToken(deadline=past)
    assert token.is_cancelled() is True
    assert token.cancel_reason() == "task deadline exceeded"


def test_future_deadline_not_cancelled() -> None:
    """Будущий дедлайн не отменяет и сообщает остаток."""
    token = CancellationToken(deadline=datetime.now(UTC) + timedelta(seconds=60))
    assert token.is_cancelled() is False
    remaining = token.remaining_seconds()
    assert remaining is not None
    assert 0 < remaining <= 60


def test_token_from_deadline_zero_means_none() -> None:
    """`TASK_DEADLINE=0` — без дедлайна."""
    assert token_from_deadline(0).deadline is None
    assert token_from_deadline(-5).deadline is None


def test_token_from_deadline_positive() -> None:
    """Положительный дедлайн создаёт токен с временем."""
    token = token_from_deadline(30)
    assert token.deadline is not None
