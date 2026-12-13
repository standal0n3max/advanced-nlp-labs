"""The durable coverage registry: statuses, coverage, and persistence across restarts."""

from __future__ import annotations

from pathlib import Path

import pytest

from anlp_nav.registry import CoverageRegistry


def test_registry_tracks_coverage(tmp_path: Path) -> None:
    """The registry counts document and fragment coverage; `is_complete` covers the whole scope."""
    registry = CoverageRegistry(tmp_path / "coverage.sqlite")
    registry.init_run("t1", scope="storage")
    registry.register_document("t1", "doc-a", path="storage/a.md")
    registry.register_document("t1", "doc-b", path="storage/b.md")
    registry.register_fragment("t1", "frag-a1", "doc-a")
    registry.register_fragment("t1", "frag-a2", "doc-a")
    registry.register_fragment("t1", "frag-b1", "doc-b")

    coverage = registry.coverage("t1")
    assert coverage.documents_total == 2
    assert coverage.fragments_total == 3
    assert set(coverage.uncovered_documents) == {"doc-a", "doc-b"}
    assert not registry.is_complete("t1")

    registry.mark_fragment_covered("t1", "frag-a1")
    registry.mark_fragment_covered("t1", "frag-a2")
    registry.mark_document_covered("t1", "doc-a")
    assert registry.is_document_covered("t1", "doc-a")
    assert registry.coverage("t1").documents_covered == 1
    assert not registry.is_complete("t1")

    registry.mark_fragment_covered("t1", "frag-b1")
    registry.mark_document_covered("t1", "doc-b")
    assert registry.is_complete("t1")
    registry.close()


def test_registry_persists_across_reopen(tmp_path: Path) -> None:
    """The registry survives reopening the file (a process restart)."""
    path = tmp_path / "coverage.sqlite"
    registry = CoverageRegistry(path)
    registry.init_run("t2")
    registry.register_document("t2", "doc-a")
    registry.register_fragment("t2", "frag-a1", "doc-a")
    registry.mark_fragment_covered("t2", "frag-a1")
    registry.set_status("t2", "partial")
    registry.close()

    reopened = CoverageRegistry(path)
    assert reopened.status("t2") == "partial"
    assert reopened.is_fragment_covered("t2", "frag-a1")
    assert not reopened.is_document_covered("t2", "doc-a")
    assert reopened.coverage("t2").fragments_covered == 1
    reopened.close()


def test_registry_registration_is_idempotent(tmp_path: Path) -> None:
    """Re-registering a document/fragment creates no duplicates."""
    registry = CoverageRegistry(tmp_path / "coverage.sqlite")
    registry.init_run("t3")
    registry.register_document("t3", "doc-a")
    registry.register_document("t3", "doc-a")
    registry.register_fragment("t3", "frag-a1", "doc-a")
    registry.register_fragment("t3", "frag-a1", "doc-a")
    coverage = registry.coverage("t3")
    assert coverage.documents_total == 1
    assert coverage.fragments_total == 1
    registry.close()


def test_registry_findings_keep_source(tmp_path: Path) -> None:
    """Found facts are stored with a source reference (document/fragment)."""
    registry = CoverageRegistry(tmp_path / "coverage.sqlite")
    registry.init_run("t4")
    registry.add_finding("t4", "факт 1", document_id="doc-a", fragment_id="frag-a1")
    registry.add_finding("t4", "факт 2", document_id="doc-a", fragment_id="frag-a2")
    findings = registry.findings("t4")
    assert [item.text for item in findings] == ["факт 1", "факт 2"]
    assert findings[0].fragment_id == "frag-a1"
    registry.close()


def test_registry_rejects_unknown_status(tmp_path: Path) -> None:
    """An invalid scan status is rejected (beartype/ValueError)."""
    from beartype.roar import BeartypeCallHintParamViolation

    registry = CoverageRegistry(tmp_path / "coverage.sqlite")
    registry.init_run("t5")
    assert registry.status("t5") == "running"
    registry.set_status("t5", "completed")
    assert registry.status("t5") == "completed"
    with pytest.raises((ValueError, BeartypeCallHintParamViolation)):
        registry.set_status("t5", "bogus")  # type: ignore[arg-type]
    registry.close()
