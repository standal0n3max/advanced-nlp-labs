"""Tests for the artifact store and tool output control (OutputGuard)."""

from __future__ import annotations

import json
from pathlib import Path

from langchain_core.messages import ToolMessage

from anlp_harness.artifacts import ArtifactStore
from anlp_harness.limits import OutputGuard


def test_artifact_save_and_read(tmp_path: Path) -> None:
    """An artifact is saved, its metadata is available, and a slice is read by line."""
    store = ArtifactStore(tmp_path / "artifacts")
    content = "\n".join(f"line {i}" for i in range(1, 21))
    record = store.save(content, source_tool="read")
    assert record.bytes > 0
    assert len(record.sha256) == 64

    fetched = store.get(record.artifact_id)
    assert fetched is not None
    assert fetched.source_tool == "read"

    payload = json.loads(store.read_range(record.artifact_id, 15, 20))
    assert payload["total_lines"] == 20
    assert "line 15" in payload["text"]
    assert "line 20" in payload["text"]
    assert "line 14" not in payload["text"]
    store.close()


def test_artifact_survives_new_instance(tmp_path: Path) -> None:
    """An artifact survives store re-creation (process restart)."""
    root = tmp_path / "artifacts"
    first = ArtifactStore(root)
    record = first.save("data", source_tool="read")
    first.close()

    second = ArtifactStore(root)
    assert second.get(record.artifact_id) is not None
    second.close()


def test_read_missing_artifact(tmp_path: Path) -> None:
    """Reading a missing artifact yields a clear error, not a crash."""
    store = ArtifactStore(tmp_path / "artifacts")
    assert "not found" in store.read_range("nope", 1, 10)
    store.close()


def test_output_guard_passes_small_result(tmp_path: Path) -> None:
    """A small result is left untouched."""
    guard = OutputGuard(
        ArtifactStore(tmp_path / "artifacts"), max_result_chars=1000, max_step_chars=10_000
    )
    result = ToolMessage(content="short answer", tool_call_id="call-1")
    out = guard.apply_limits("read", result)
    assert isinstance(out, ToolMessage)
    assert out.content == "short answer"


def test_output_guard_offloads_large_result(tmp_path: Path) -> None:
    """A large result goes to an artifact; the model receives an excerpt and a reference."""
    guard = OutputGuard(
        ArtifactStore(tmp_path / "artifacts"), max_result_chars=100, max_step_chars=10_000
    )
    big = "X" * 5000
    result = ToolMessage(content=big, tool_call_id="call-1")
    out = guard.apply_limits("read", result)
    assert isinstance(out, ToolMessage)
    payload = json.loads(str(out.content))
    assert payload["truncated"] is True
    assert len(payload["excerpt"]) == 100
    artifact_id = payload["artifact_id"]

    # The full output is available via read_artifact.
    full = guard.artifacts.read_range(artifact_id, 1, 0)
    assert big in json.loads(full)["text"]


def test_output_guard_aggregate_limit(tmp_path: Path) -> None:
    """The per-step aggregate is bounded even when each result fits on its own."""
    guard = OutputGuard(
        ArtifactStore(tmp_path / "artifacts"), max_result_chars=1000, max_step_chars=150
    )
    guard.reset_step()
    first = ToolMessage(content="A" * 100, tool_call_id="call-1")
    second = ToolMessage(content="B" * 100, tool_call_id="call-2")
    out_first = guard.apply_limits("read", first)
    out_second = guard.apply_limits("read", second)
    assert isinstance(out_first, ToolMessage)
    assert out_first.content == "A" * 100
    assert isinstance(out_second, ToolMessage)
    payload = json.loads(str(out_second.content))
    assert payload["reason"] == "aggregate_step_limit"


def test_output_guard_reset_step(tmp_path: Path) -> None:
    """After a step reset the aggregate is counted from scratch."""
    guard = OutputGuard(
        ArtifactStore(tmp_path / "artifacts"), max_result_chars=1000, max_step_chars=150
    )
    guard.reset_step()
    guard.apply_limits("read", ToolMessage(content="A" * 100, tool_call_id="c1"))
    guard.reset_step()
    out = guard.apply_limits("read", ToolMessage(content="B" * 100, tool_call_id="c2"))
    assert isinstance(out, ToolMessage)
    assert out.content == "B" * 100
