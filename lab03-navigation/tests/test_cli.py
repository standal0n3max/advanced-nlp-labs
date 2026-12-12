"""M6: CLI-поверхность Lab 03 — парсер и coverage.

Синхронные команды (парсер, `coverage_report`) проверяются без сети и ES;
async-команды (`ask`/`chat`) требуют ES/LLM и проверяются в реальном прогоне
(`traces/*.jsonl`).
"""

from __future__ import annotations

from pathlib import Path

from anlp_nav.cli import build_parser, coverage_report
from anlp_nav.registry import CoverageRegistry


def test_parser_has_all_m6_commands() -> None:
    """CLI содержит все команды M3–M6."""
    parser = build_parser()
    actions = [a for a in parser._actions if a.dest == "cmd"]  # noqa: SLF001 - проверка парсера
    choices = set(actions[0].choices or {})
    assert {
        "bootstrap-es", "ingest", "nav", "search", "ask", "chat", "coverage",
        "status", "state", "history", "pause", "resume", "cancel", "graph", "limits",
    } <= choices


def test_parser_accepts_ask_and_limits() -> None:
    """`ask` принимает текст, `limits` — числовые лимиты."""
    parser = build_parser()
    ask = parser.parse_args(["ask", "что такое кворум?"])
    assert ask.cmd == "ask" and ask.text == "что такое кворум?"
    limits = parser.parse_args(["limits", "--steps", "120"])
    assert limits.steps == 120


def test_coverage_report_prints_registry(tmp_path: Path) -> None:
    """`coverage_report` печатает статус и покрытие из durable-реестра."""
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
    """Без реестра `coverage` возвращает код 1 (понятная ошибка)."""
    assert coverage_report(tmp_path / "coverage.sqlite", "demo") == 1


def test_coverage_report_unknown_task(tmp_path: Path) -> None:
    """Задача обхода отсутствует в реестре — код 1."""
    path = tmp_path / "coverage.sqlite"
    CoverageRegistry(path).close()
    assert coverage_report(path, "unknown") == 1
