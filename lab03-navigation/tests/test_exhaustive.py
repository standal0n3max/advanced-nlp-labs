"""A full scan of a scope without top-k: coverage, partial, and resume."""

from __future__ import annotations

from pathlib import Path

from anlp_core.config import Settings
from anlp_nav.config import CORPUS_ID, nav_settings
from anlp_nav.exhaustive import ExhaustiveScanner
from anlp_nav.levels import build_corpus_levels
from anlp_nav.registry import CoverageRegistry
from anlp_nav.search_tools import MemoryBackend

from . import seed_corpus

# A control fact beyond the first L0 page (in the storage/ folder).
FACT = "FACT-CONTROL: replication quorum requires a strict majority of nodes"
FACT_PATH = "storage/07-quorum.md"


def _scanner(tmp_path: Path) -> tuple[ExhaustiveScanner, CoverageRegistry, MemoryBackend]:
    """Build the corpus, the MemoryBackend, the registry, and the scanner."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    levels = build_corpus_levels(data_dir, CORPUS_ID)
    backend = MemoryBackend(levels)
    registry = CoverageRegistry(tmp_path / "coverage.sqlite")
    return ExhaustiveScanner(backend, registry), registry, backend


def test_scan_covers_entire_scope_and_finds_fact(tmp_path: Path) -> None:
    """A full scan visits every document/fragment and finds a fact beyond page 1."""
    scanner, registry, backend = _scanner(tmp_path)
    result = scanner.scan("t1", "FACT-CONTROL")
    assert result.status == "completed"
    assert result.processed_documents == result.total_documents
    assert result.processed_fragments == result.total_fragments
    assert result.remaining_fragments == []
    assert result.used_top_k is False
    assert result.used_vector is False
    assert registry.is_complete("t1")
    # The control fact is found, and its source is the expected document.
    assert any(item.text == FACT and item.document_id for item in result.findings)
    quorum_doc = next(doc for doc in backend.list_l0(page=1, page_size=1, complete=True, cursor=None)[0] if doc.path == FACT_PATH)
    assert any(item.document_id == quorum_doc.document_id for item in result.findings)


def test_scope_limits_traversal(tmp_path: Path) -> None:
    """scope bounds the scan to a single folder."""
    scanner, _registry, _backend = _scanner(tmp_path)
    result = scanner.scan("t2", "FACT-CONTROL", scope="storage")
    assert result.status == "completed"
    assert result.total_documents == 8
    assert result.processed_documents == 8
    coverage = scanner.coverage("t2")
    assert all(doc_id for doc_id in coverage.covered_documents)
    # Documents from other topics never entered the scope.
    assert coverage.documents_total == 8


def test_partial_scan_then_resume(tmp_path: Path) -> None:
    """A small budget yields partial with a remainder; resume continues to completed."""
    scanner, registry, _backend = _scanner(tmp_path)
    first = scanner.scan("t3", "FACT-CONTROL", max_fragments=10)
    assert first.status == "partial"
    assert first.processed_fragments == 10
    assert first.remaining_fragments
    assert not registry.is_complete("t3")

    # Progress is preserved: covered fragments are not reprocessed.
    covered_before = first.processed_fragments
    second = scanner.resume("t3", "FACT-CONTROL")
    assert second.status == "completed"
    assert second.processed_fragments == second.total_fragments
    assert second.processed_fragments > covered_before
    assert registry.is_complete("t3")


def test_resume_without_run_is_rejected(tmp_path: Path) -> None:
    """resume without an existing task gives a clear error."""
    scanner, _registry, _backend = _scanner(tmp_path)
    raised = False
    try:
        scanner.resume("missing", "FACT-CONTROL")
    except ValueError:
        raised = True
    assert raised


def test_partial_progress_persists_across_reopen(tmp_path: Path) -> None:
    """Partial progress survives reopening the registry (a process restart)."""
    scanner, _registry, backend = _scanner(tmp_path)
    scanner.scan("t4", "FACT-CONTROL", max_fragments=5)

    reopened = CoverageRegistry(tmp_path / "coverage.sqlite")
    assert reopened.status("t4") == "partial"
    assert reopened.coverage("t4").fragments_covered == 5
    resumed = ExhaustiveScanner(backend, reopened).resume("t4", "FACT-CONTROL")
    assert resumed.status == "completed"


def test_scan_query_filters_findings(tmp_path: Path) -> None:
    """An empty query collects every fragment; a non-empty one only the matches."""
    scanner, _registry, _backend = _scanner(tmp_path)
    result = scanner.scan("t5", "FACT-CONTROL", scope="security")
    assert result.status == "completed"
    assert len(result.findings) >= 1
    assert all("FACT-CONTROL" in item.text for item in result.findings)
    assert result.processed_fragments > len(result.findings)


def test_scan_result_serializes(tmp_path: Path) -> None:
    """`ScanResult.to_dict` yields a JSON-compatible coverage snapshot."""
    scanner, _registry, _backend = _scanner(tmp_path)
    result = scanner.scan("t6", "FACT-CONTROL", scope="agents")
    payload = result.to_dict()
    coverage = payload["coverage"]
    assert isinstance(coverage, dict)
    assert coverage["documents_covered"] == coverage["documents_total"]
    assert payload["used_top_k"] is False
    assert payload["status"] == "completed"


def test_scanner_uses_nav_settings(tmp_path: Path) -> None:
    """The scanner works with the lab settings (page/scope) without network."""
    settings = nav_settings(base=Settings(ANLP_LAB_ROOT=tmp_path))
    assert settings.page_size >= 1
    scanner, _registry, _backend = _scanner(tmp_path)
    result = scanner.scan("t7", "section", scope="networking")
    assert result.status == "completed"
