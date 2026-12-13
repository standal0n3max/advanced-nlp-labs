"""Task state tests: status machine, queue, operation keys, restart."""

from __future__ import annotations

from pathlib import Path

from anlp_harness.state import StateStore, can_transition


def test_init_task_defaults(tmp_path: Path) -> None:
    """A new task is created in the queued status."""
    store = StateStore(tmp_path / "s.sqlite")
    store.init_task("t1", goal="goal", topic="topic")
    state = store.state("t1")
    assert state is not None
    assert state.status == "queued"
    assert state.goal == "goal"
    store.close()


def test_status_transitions(tmp_path: Path) -> None:
    """Allowed status transitions succeed, forbidden ones do not."""
    store = StateStore(tmp_path / "s.sqlite")
    store.init_task("t1")
    assert store.set_status("t1", "running") is True
    assert store.set_status("t1", "paused") is True
    assert store.set_status("t1", "running") is True
    assert store.set_status("t1", "completed") is True
    # There is no going back from completed.
    assert store.set_status("t1", "running") is False
    store.close()


def test_can_transition_rules() -> None:
    """Status-machine rules: an unfinished task is not marked completed directly."""
    assert can_transition("running", "completed") is True
    assert can_transition("queued", "completed") is False
    assert can_transition("completed", "running") is False


def test_update_fields(tmp_path: Path) -> None:
    """The task's text fields are updated selectively."""
    store = StateStore(tmp_path / "s.sqlite")
    store.init_task("t1")
    store.update_fields("t1", summary="summary", progress="50%")
    state = store.state("t1")
    assert state is not None
    assert state.summary == "summary"
    assert state.progress == "50%"
    assert state.goal == ""
    store.close()


def test_operation_keys_idempotent(tmp_path: Path) -> None:
    """A repeated operation key does not create a second artifact (mark_operation=False)."""
    store = StateStore(tmp_path / "s.sqlite")
    store.init_task("t1")
    assert store.mark_operation("t1", "report:2026") is True
    assert store.mark_operation("t1", "report:2026") is False
    assert store.has_operation("t1", "report:2026") is True
    store.close()


def test_url_queue_dedup_and_counts(tmp_path: Path) -> None:
    """Duplicate URLs are not added; the counters reflect the statuses."""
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
    """A URL decision keeps the rejection reason."""
    store = StateStore(tmp_path / "s.sqlite")
    store.init_task("t1")
    store.add_url("t1", "https://a.test")
    store.select_url("t1", "https://a.test", selected=False, reason="irrelevant")
    record = store.url_record("t1", "https://a.test")
    assert record is not None
    assert record.selected is False
    assert record.reject_reason == "irrelevant"
    store.close()


def test_processed_ranges_dedup(tmp_path: Path) -> None:
    """A repeated range is not duplicated."""
    store = StateStore(tmp_path / "s.sqlite")
    store.init_task("t1")
    assert store.add_range("t1", "doc1", 1, 10, content_hash="h") is True
    assert store.add_range("t1", "doc1", 1, 10, content_hash="h") is False
    assert store.processed_ranges("t1") == [("doc1", 1, 10)]
    store.close()


def test_search_queries_history(tmp_path: Path) -> None:
    """The query history is kept without duplicates."""
    store = StateStore(tmp_path / "s.sqlite")
    store.init_task("t1")
    store.add_search_query("t1", "q1")
    store.add_search_query("t1", "q1")
    store.add_search_query("t1", "q2")
    assert store.search_queries("t1") == ["q1", "q2"]
    store.close()


def test_evidence_and_errors(tmp_path: Path) -> None:
    """Facts and errors are saved and read back."""
    store = StateStore(tmp_path / "s.sqlite")
    store.init_task("t1")
    store.add_evidence("t1", "fact", source="doc.md:3")
    store.add_error("t1", "network error")
    assert store.evidence("t1")[0]["source"] == "doc.md:3"
    assert store.errors("t1") == ["network error"]
    store.close()


def test_state_survives_restart(tmp_path: Path) -> None:
    """A new instance on the same file sees the saved state (restart)."""
    path = tmp_path / "s.sqlite"
    first = StateStore(path)
    first.init_task("t1", goal="goal")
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
