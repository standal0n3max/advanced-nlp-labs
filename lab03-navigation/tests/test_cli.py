"""The Lab 03 CLI surface: the parser and coverage.

Synchronous commands (the parser, `coverage_report`) are tested without network or ES;
the async commands (`ask`/`chat`) need ES/LLM and are exercised in a real run
(`traces/*.jsonl`).
"""

from __future__ import annotations

from pathlib import Path

from anlp_nav.cli import build_parser, coverage_report
from anlp_nav.registry import CoverageRegistry


def test_parser_has_all_commands() -> None:
    """The CLI has every command."""
    parser = build_parser()
    actions = [a for a in parser._actions if a.dest == "cmd"]  # noqa: SLF001 - parser inspection
    choices = set(actions[0].choices or {})
    assert {
        "bootstrap-es", "ingest", "nav", "search", "ask", "chat", "coverage",
        "status", "state", "history", "pause", "resume", "cancel", "graph", "limits",
    } <= choices


def test_parser_accepts_ask_and_limits() -> None:
    """`ask` takes text; `limits` takes numeric limits."""
    parser = build_parser()
    ask = parser.parse_args(["ask", "what is a quorum?"])
    assert ask.cmd == "ask" and ask.text == "what is a quorum?"
    limits = parser.parse_args(["limits", "--steps", "120"])
    assert limits.steps == 120


def test_coverage_report_prints_registry(tmp_path: Path) -> None:
    """`coverage_report` prints the status and coverage from the durable registry."""
    path = tmp_path / "coverage.sqlite"
    registry = CoverageRegistry(path)
    registry.init_run("demo:exhaustive", scope="storage")
    registry.register_document("demo:exhaustive", "doc-a")
    registry.register_fragment("demo:exhaustive", "frag-a1", "doc-a")
    registry.mark_fragment_covered("demo:exhaustive", "frag-a1")
    registry.mark_document_covered("demo:exhaustive", "doc-a")
    registry.set_status("demo:exhaustive", "completed")
    registry.close()

    assert coverage_report(path, "demo") == 0


def test_coverage_report_missing_registry(tmp_path: Path) -> None:
    """Without a registry, `coverage` returns code 1 (a clear error)."""
    assert coverage_report(tmp_path / "coverage.sqlite", "demo") == 1


def test_coverage_report_unknown_task(tmp_path: Path) -> None:
    """The scan task is absent from the registry — code 1."""
    path = tmp_path / "coverage.sqlite"
    CoverageRegistry(path).close()
    assert coverage_report(path, "unknown") == 1
