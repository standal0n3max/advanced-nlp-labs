"""The corpus generator (volume, topics, control facts, manifest, catalog)."""

from __future__ import annotations

import json
from pathlib import Path

from anlp_nav.config import CORPUS_ID
from anlp_nav.levels import build_corpus_levels, validate_levels

from . import seed_corpus


def test_seed_corpus_volume(tmp_path: Path) -> None:
    """The corpus has >=40 documents and >=200 L2 fragments."""
    metrics = seed_corpus.seed(tmp_path / "data")
    assert metrics["documents"] >= 40
    assert metrics["fragments"] >= 200
    assert metrics["themes"] >= 3


def test_seed_corpus_multiple_themes(tmp_path: Path) -> None:
    """Several topic folders with documents."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    themes = {path.name for path in data_dir.iterdir() if path.is_dir()}
    assert {"storage", "search", "agents", "networking", "security"} <= themes


def test_seed_corpus_validates(tmp_path: Path) -> None:
    """The generated corpus passes level validation."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    levels = build_corpus_levels(data_dir, CORPUS_ID)
    validate_levels(levels)


def test_control_facts_present(tmp_path: Path) -> None:
    """Every control fact is present in the corpus."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    found = seed_corpus.find_control_facts(data_dir)
    assert len(found) == len(seed_corpus.CONTROL_FACTS)


def test_control_facts_beyond_first_page(tmp_path: Path) -> None:
    """Some control facts lie beyond the first L0 page (page_size=10)."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    levels = build_corpus_levels(data_dir, CORPUS_ID)
    page_size = 10
    first_page_paths = {doc.path for doc in levels.l0[:page_size]}
    fact_paths = {path for _fact, path in seed_corpus.CONTROL_FACTS}
    assert fact_paths - first_page_paths, "expected facts beyond the first page"


def test_manifest_is_frozen_listing(tmp_path: Path) -> None:
    """manifest.json holds document_id/path/title/hash across the whole corpus."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    seed_corpus.write_metadata(data_dir, tmp_path)
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert len(manifest) >= 40
    for entry in manifest:
        assert {"document_id", "path", "title", "hash"} <= set(entry)


def test_catalog_is_lab01_compatible(tmp_path: Path) -> None:
    """catalog.json is compatible with Lab 01 (`CatalogDocument`)."""
    from anlp_core.schemas import CatalogDocument

    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    seed_corpus.write_metadata(data_dir, tmp_path)
    raw = json.loads((tmp_path / "catalog.json").read_text(encoding="utf-8"))
    assert raw
    for document_id, item in raw.items():
        document = CatalogDocument.model_validate(item)
        assert document.document_id == document_id
        assert document.indexing_status == "indexed"


def test_cross_document_links(tmp_path: Path) -> None:
    """Documents link to each other (cross-document links)."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    text = (data_dir / "storage" / "01-replication.md").read_text(encoding="utf-8")
    assert "intersects with the document" in text
