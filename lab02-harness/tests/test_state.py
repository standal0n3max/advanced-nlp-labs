"""Тесты состояния задачи: статусная машина, очередь, ключи операций, рестарт."""

from __future__ import annotations

from pathlib import Path

from anlp_harness.state import StateStore, can_transition


def test_init_task_defaults(tmp_path: Path) -> None:
    """Новая задача создаётся в статусе queued."""
    store = StateStore(tmp_path / "s.sqlite")
    store.init_task("t1", goal="цель", topic="тема")
    state = store.state("t1")
    assert state is not None
    assert state.status == "queued"
    assert state.goal == "цель"
    store.close()


def test_status_transitions(tmp_path: Path) -> None:
    """Допустимые переходы статуса выполняются, запрещённые — нет."""
    store = StateStore(tmp_path / "s.sqlite")
    store.init_task("t1")
    assert store.set_status("t1", "running") is True
    assert store.set_status("t1", "paused") is True
    assert store.set_status("t1", "running") is True
    assert store.set_status("t1", "completed") is True
    # Из completed назад нельзя.
    assert store.set_status("t1", "running") is False
    store.close()


def test_can_transition_rules() -> None:
    """Правила статусной машины: незавершённое не помечается completed напрямую."""
    assert can_transition("running", "completed") is True
    assert can_transition("queued", "completed") is False
    assert can_transition("completed", "running") is False


def test_update_fields(tmp_path: Path) -> None:
    """Текстовые поля задачи обновляются выборочно."""
    store = StateStore(tmp_path / "s.sqlite")
    store.init_task("t1")
    store.update_fields("t1", summary="сводка", progress="50%")
    state = store.state("t1")
    assert state is not None
    assert state.summary == "сводка"
    assert state.progress == "50%"
    assert state.goal == ""
    store.close()


def test_operation_keys_idempotent(tmp_path: Path) -> None:
    """Повтор ключа операции не создаёт второй артефакт (mark_operation=False)."""
    store = StateStore(tmp_path / "s.sqlite")
    store.init_task("t1")
    assert store.mark_operation("t1", "report:2026") is True
    assert store.mark_operation("t1", "report:2026") is False
    assert store.has_operation("t1", "report:2026") is True
    store.close()


def test_url_queue_dedup_and_counts(tmp_path: Path) -> None:
    """Дубли URL не добавляются; счётчики отражают статусы."""
    store = StateStore(tmp_path / "s.sqlite")
    store.init_task("t1")
    assert store.add_url("t1", "https://a.test", discovered_query="q") is True
    assert store.add_url("t1", "https://a.test", discovered_query="q") is False
    store.add_url("t1", "https://b.test")
    store.update_url("t1", "https://b.test", status="done", http_status=200, bytes_count=10)
    counts = store.queue_counts("t1")
    assert counts["pending"] == 1
    assert counts["done"] == 1
    store.close()


def test_url_selection_reason(tmp_path: Path) -> None:
    """Решение по URL сохраняет причину отклонения."""
    store = StateStore(tmp_path / "s.sqlite")
    store.init_task("t1")
    store.add_url("t1", "https://a.test")
    store.select_url("t1", "https://a.test", selected=False, reason="нерелевантно")
    record = store.url_record("t1", "https://a.test")
    assert record is not None
    assert record.selected is False
    assert record.reject_reason == "нерелевантно"
    store.close()


def test_processed_ranges_dedup(tmp_path: Path) -> None:
    """Повторный диапазон не дублируется."""
    store = StateStore(tmp_path / "s.sqlite")
    store.init_task("t1")
    assert store.add_range("t1", "doc1", 1, 10, content_hash="h") is True
    assert store.add_range("t1", "doc1", 1, 10, content_hash="h") is False
    assert store.processed_ranges("t1") == [("doc1", 1, 10)]
    store.close()


def test_search_queries_history(tmp_path: Path) -> None:
    """История запросов сохраняется без дублей."""
    store = StateStore(tmp_path / "s.sqlite")
    store.init_task("t1")
    store.add_search_query("t1", "q1")
    store.add_search_query("t1", "q1")
    store.add_search_query("t1", "q2")
    assert store.search_queries("t1") == ["q1", "q2"]
    store.close()


def test_evidence_and_errors(tmp_path: Path) -> None:
    """Факты и ошибки сохраняются и читаются."""
    store = StateStore(tmp_path / "s.sqlite")
    store.init_task("t1")
    store.add_evidence("t1", "факт", source="doc.md:3")
    store.add_error("t1", "ошибка сети")
    assert store.evidence("t1")[0]["source"] == "doc.md:3"
    assert store.errors("t1") == ["ошибка сети"]
    store.close()


def test_state_survives_restart(tmp_path: Path) -> None:
    """Новый экземпляр на том же файле видит сохранённое состояние (рестарт)."""
    path = tmp_path / "s.sqlite"
    first = StateStore(path)
    first.init_task("t1", goal="цель")
    first.set_status("t1", "running")
    first.add_url("t1", "https://a.test")
    first.mark_operation("t1", "key-1")
    first.close()

    second = StateStore(path)
    state = second.state("t1")
    assert state is not None
    assert state.status == "running"
    assert second.queue_counts("t1")["pending"] == 1
    assert second.has_operation("t1", "key-1") is True
    second.close()
