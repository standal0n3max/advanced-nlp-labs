"""Deterministic L0/L1/L2 building and contract validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from anlp_agent.catalog import excerpt_id
from anlp_nav.config import CORPUS_ID
from anlp_nav.levels import (
    build_corpus_levels,
    build_document_levels,
    default_document_id,
    iter_corpus_files,
    validate_levels,
)
from anlp_nav.schemas import CorpusDocument, DocSummary, Fragment


def _write(root: Path, relative_path: str, text: str) -> Path:
    target = root / relative_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


DOC = """# Document title

Introductory paragraph without a heading.

## First section

First paragraph of the section.

Second paragraph of the section.

## Second section

One more paragraph.
"""


def test_document_id_is_deterministic_and_path_based() -> None:
    """document_id is stable and derived from the relative path."""
    first = default_document_id("storage/01-replication.md")
    second = default_document_id("storage/01-replication.md")
    other = default_document_id("storage/02-sharding.md")
    assert first == second
    assert first != other
    assert len(first) == 32


def test_build_levels_from_single_document(tmp_path: Path) -> None:
    """L0/L1/L2 of one document: sections, fragments, positions, references."""
    file_path = _write(tmp_path, "topic/doc.md", DOC)
    levels = build_document_levels(file_path, tmp_path, CORPUS_ID)

    assert isinstance(levels.l0, CorpusDocument)
    assert isinstance(levels.l1, DocSummary)
    assert all(isinstance(fragment, Fragment) for fragment in levels.l2)

    assert levels.l0.title == "Document title"
    assert levels.l0.category == "topic"
    assert levels.l0.l1_pointer == levels.l0.document_id
    assert levels.l0.path == "topic/doc.md"

    # Sections: 3 headings (the document starts with a heading — no preamble).
    assert len(levels.l1.structure) == 3
    assert [section.title for section in levels.l1.structure] == [
        "Document title",
        "First section",
        "Second section",
    ]

    # 4 paragraphs -> 4 fragments at positions 1..4.
    assert [fragment.position for fragment in levels.l2] == [1, 2, 3, 4]
    assert all(fragment.document_id == levels.l0.document_id for fragment in levels.l2)
    section_ids = {section.section_id for section in levels.l1.structure}
    assert all(fragment.section_id in section_ids for fragment in levels.l2)


def test_fragment_id_matches_lab01_excerpt_id(tmp_path: Path) -> None:
    """fragment_id reproduces the Lab 01 formula (key compatibility)."""
    file_path = _write(tmp_path, "doc.md", DOC)
    levels = build_document_levels(file_path, tmp_path, CORPUS_ID)
    fragment = levels.l2[0]
    expected = excerpt_id(
        levels.l0.document_id, levels.l0.content_hash, fragment.start_line, fragment.end_line
    )
    assert fragment.fragment_id == expected


def test_rebuild_is_stable(tmp_path: Path) -> None:
    """Rebuilding yields the same IDs (reproducibility and dedup)."""
    _write(tmp_path, "a/doc.md", DOC)
    first = build_corpus_levels(tmp_path, CORPUS_ID)
    second = build_corpus_levels(tmp_path, CORPUS_ID)
    assert [doc.document_id for doc in first.l0] == [doc.document_id for doc in second.l0]
    assert [frag.fragment_id for frag in first.l2] == [frag.fragment_id for frag in second.l2]


def test_long_paragraph_is_split(tmp_path: Path) -> None:
    """A long paragraph is split into fragments no longer than the limit."""
    body = "\n".join(f"line {index}" for index in range(1, 101))
    file_path = _write(tmp_path, "long.md", f"# Doc\n\n{body}\n")
    levels = build_document_levels(file_path, tmp_path, CORPUS_ID, max_fragment_lines=40)
    assert len(levels.l2) == 3
    assert all(fragment.end_line - fragment.start_line + 1 <= 40 for fragment in levels.l2)
    # Positions are continuous 1..3.
    assert [fragment.position for fragment in levels.l2] == [1, 2, 3]


def test_document_without_headings(tmp_path: Path) -> None:
    """A document without headings yields a single section for the whole text."""
    file_path = _write(tmp_path, "plain.md", "Just text.\n\nSecond paragraph.\n")
    levels = build_document_levels(file_path, tmp_path, CORPUS_ID)
    assert len(levels.l1.structure) == 1
    assert levels.l1.structure[0].title == "(no title)"
    assert len(levels.l2) == 2


def test_exclude_dirs_filters_corpus(tmp_path: Path) -> None:
    """The additive `exclude_dirs` filters service directories out of the corpus.

    By default (an empty tuple) the behavior is unchanged; with `("_reports",)` the report
    files never reach L0/L1/L2 — Lab 04 keeps reports outside the analysis inputs.
    """
    _write(tmp_path, "topic/doc.md", DOC)
    _write(tmp_path, "_reports/topics_2026.md", "# Report\n\nTopic.\n")

    with_reports = build_corpus_levels(tmp_path, CORPUS_ID)
    assert {doc.path for doc in with_reports.l0} == {"topic/doc.md", "_reports/topics_2026.md"}

    without_reports = build_corpus_levels(tmp_path, CORPUS_ID, exclude_dirs=("_reports",))
    assert {doc.path for doc in without_reports.l0} == {"topic/doc.md"}
    assert all("_reports" not in fragment.path for fragment in without_reports.l2)


def test_iter_corpus_files_exclude_dirs(tmp_path: Path) -> None:
    """`iter_corpus_files` skips files in excluded directories."""
    _write(tmp_path, "a.md", "# A\n")
    _write(tmp_path, "_reports/b.md", "# B\n")
    _write(tmp_path, "sub/_reports/c.md", "# C\n")

    assert len(iter_corpus_files(tmp_path)) == 3
    kept = iter_corpus_files(tmp_path, exclude_dirs=("_reports",))
    assert [path.name for path in kept] == ["a.md"]


def test_empty_document(tmp_path: Path) -> None:
    """An empty document yields no fragments, but still yields L0/L1."""
    file_path = _write(tmp_path, "empty.md", "")
    levels = build_document_levels(file_path, tmp_path, CORPUS_ID)
    assert levels.l2 == []
    assert levels.l0.title == "empty"
    assert "0 L2 fragments" in levels.l1.summary


def test_validate_levels_accepts_corpus(corpus_dir: Path) -> None:
    """Validation passes on the generated corpus."""
    levels = build_corpus_levels(corpus_dir, CORPUS_ID)
    validate_levels(levels)
    assert len(levels.l0) >= 40
    assert len(levels.l2) >= 200


def test_validate_levels_rejects_unknown_document(corpus_dir: Path) -> None:
    """A fragment with an unknown document_id is rejected by the validator."""
    levels = build_corpus_levels(corpus_dir, CORPUS_ID)
    broken = levels.l2[0].model_copy(update={"document_id": "no-such-doc"})
    levels.l2[0] = broken
    with pytest.raises(ValueError):
        validate_levels(levels)


def test_validate_levels_rejects_bad_fragment_id(corpus_dir: Path) -> None:
    """A forged fragment_id does not reproduce — a validation error."""
    levels = build_corpus_levels(corpus_dir, CORPUS_ID)
    levels.l2[0] = levels.l2[0].model_copy(update={"fragment_id": "deadbeef"})
    with pytest.raises(ValueError):
        validate_levels(levels)
