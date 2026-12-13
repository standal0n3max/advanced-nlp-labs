"""Tests for selective reading: line ranges, page markers, in-document search."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from anlp_harness.ranges import (
    DocumentReader,
    build_range_tools,
    find_page_markers,
    page_to_lines,
)

# A document with explicit page markers for checking the mapping.
DOC = """[[page 1]]
Start of the document.
Opening fact: search starts with an index.

[[page 2]]
Middle of the document.
Middle fact: ranking by BM25.

[[page 3]]
End of the document.
Closing fact: hybrid search.
"""


def _reader(tmp_path: Path) -> DocumentReader:
    """Create a reader with a single document in the temporary root."""
    (tmp_path / "doc.md").write_text(DOC, encoding="utf-8")
    return DocumentReader(tmp_path)


def test_find_page_markers() -> None:
    """Page markers are found with their line numbers (1-based)."""
    markers = find_page_markers(DOC)
    assert markers == [(1, 1), (2, 5), (3, 9)]


def test_page_to_lines_mapping() -> None:
    """Each page maps to a line range up to the next marker."""
    mapping = page_to_lines(DOC)
    assert mapping[1] == (1, 4)
    assert mapping[2] == (5, 8)
    assert mapping[3] == (9, 11)


def test_read_range_returns_lines(tmp_path: Path) -> None:
    """read_range returns the requested lines with metadata."""
    reader = _reader(tmp_path)
    payload = json.loads(reader.read_range("doc.md", 2, 3))
    assert payload["ok"] is True
    assert payload["start_line"] == 2
    assert "Start of the document." in payload["text"]
    assert payload["total_lines"] == 11


def test_read_range_rejects_bad_bounds(tmp_path: Path) -> None:
    """Invalid range bounds are rejected."""
    reader = _reader(tmp_path)
    assert json.loads(reader.read_range("doc.md", 0, 3))["ok"] is False
    assert json.loads(reader.read_range("doc.md", 5, 3))["ok"] is False


def test_read_range_escapes_root(tmp_path: Path) -> None:
    """An escape from the root is rejected."""
    reader = _reader(tmp_path)
    payload = json.loads(reader.read_range("../secret.md", 1, 1))
    assert payload["ok"] is False


def test_read_page_by_marker(tmp_path: Path) -> None:
    """A page is read by marker as a line range."""
    reader = _reader(tmp_path)
    payload = json.loads(reader.read_page("doc.md", 2))
    assert payload["ok"] is True
    assert "Middle fact" in payload["text"]
    assert payload["start_line"] == 5


def test_read_page_missing(tmp_path: Path) -> None:
    """A missing page yields a clear error."""
    reader = _reader(tmp_path)
    payload = json.loads(reader.read_page("doc.md", 99))
    assert payload["ok"] is False
    assert payload["pages"] == [1, 2, 3]


def test_search_in_document(tmp_path: Path) -> None:
    """An in-document search returns the line numbers of the matches."""
    reader = _reader(tmp_path)
    payload = json.loads(reader.search("doc.md", "fact"))
    assert payload["ok"] is True
    assert payload["count"] == 3
    assert [match["line"] for match in payload["matches"]] == [3, 7, 11]


def test_search_empty_pattern(tmp_path: Path) -> None:
    """An empty pattern is rejected."""
    reader = _reader(tmp_path)
    assert json.loads(reader.search("doc.md", ""))["ok"] is False


def test_page_map(tmp_path: Path) -> None:
    """page_map returns the page map of the document."""
    reader = _reader(tmp_path)
    payload = json.loads(reader.page_map("doc.md"))
    assert payload["ok"] is True
    assert payload["pages"]["2"] == [5, 8]


def test_build_range_tools_names(tmp_path: Path) -> None:
    """The assembled tools have the expected names."""
    tools = build_range_tools(tmp_path)
    names = {tool.name for tool in tools}
    assert names == {"read_range", "read_page", "search_in_document", "page_map"}


def test_build_range_tools_invoke(tmp_path: Path) -> None:
    """The read_page tool works through invoke."""
    tools = {tool.name: tool for tool in build_range_tools(tmp_path)}
    (tmp_path / "doc.md").write_text(DOC, encoding="utf-8")
    raw: Any = tools["read_page"].invoke({"path": "doc.md", "page": 1})
    payload = json.loads(raw)
    assert payload["ok"] is True
    assert "Opening fact" in payload["text"]
