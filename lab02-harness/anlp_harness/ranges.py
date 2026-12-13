"""Selective reading of large documents: line ranges and text search.

We read line/page ranges and search the full text, preserving `document_id`,
`content_hash`, and the range, then return to the found fragments. A 500+ page
document cannot be inserted into the prompt whole.

Page markers: lines like `[[page N]]`, `=== Page N ===`, `--- page N ---`, or
`[стр. N]` map to line numbers, so a "page" is returned as a range.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from beartype import beartype
from langchain_core.tools import BaseTool, tool

from anlp_core.paths import PathEscapeError, relative_to_root, safe_path

# Regular expression for page markers in the text.
PAGE_MARKER = re.compile(
    r"^\s*(?:\[\[\s*page\s+(\d+)\s*\]\]|===\s*page\s+(\d+)\s*===|---\s*page\s+(\d+)\s*---|\[\s*(?:стр|page)\.?\s*(\d+)\s*\])",
    re.IGNORECASE,
)


@beartype
def find_page_markers(text: str) -> list[tuple[int, int]]:
    """Find page markers: a list of (page_number, line_number) (1-based lines)."""
    markers: list[tuple[int, int]] = []
    for line_no, line in enumerate(text.splitlines(), 1):
        match = PAGE_MARKER.match(line)
        if match is None:
            continue
        page = next((int(group) for group in match.groups() if group is not None), 0)
        if page > 0:
            markers.append((page, line_no))
    return markers


@beartype
def page_to_lines(text: str) -> dict[int, tuple[int, int]]:
    """Map page -> (start_line, end_line) from the document's markers."""
    markers = find_page_markers(text)
    result: dict[int, tuple[int, int]] = {}
    total = len(text.splitlines())
    for index, (page, start) in enumerate(markers):
        end = markers[index + 1][1] - 1 if index + 1 < len(markers) else total
        result[page] = (start, end)
    return result


@dataclass
class DocumentReader:
    """Reads ranges and searches documents inside the task root."""

    root: Path

    def _read(self, path: str) -> tuple[Path, str]:
        """Read a file inside the root (errors raised as exceptions)."""
        target = safe_path(self.root, path, must_exist=True)
        if not target.is_file():
            raise FileNotFoundError(f"not a file: {path}")
        return target, target.read_text(encoding="utf-8", errors="replace")

    @beartype
    def read_range(self, path: str, start_line: int, end_line: int) -> str:
        """Read lines [start_line..end_line] (1-based); 0 for end means to the end."""
        if start_line < 1:
            return self._err("start_line must be >= 1", path=path)
        try:
            target, text = self._read(path)
        except (PathEscapeError, FileNotFoundError, OSError) as exc:
            return self._err(str(exc), path=path)
        lines = text.splitlines()
        last = end_line if end_line > 0 else len(lines)
        if last < start_line:
            return self._err("end_line is less than start_line", path=path)
        selected = lines[start_line - 1 : last]
        return json.dumps(
            {
                "ok": True,
                "path": relative_to_root(self.root, target),
                "start_line": start_line,
                "end_line": min(last, len(lines)),
                "total_lines": len(lines),
                "text": "\n".join(selected),
            },
            ensure_ascii=False,
        )

    @beartype
    def read_page(self, path: str, page: int) -> str:
        """Read a "page" by its page marker (a line range)."""
        try:
            target, text = self._read(path)
        except (PathEscapeError, FileNotFoundError, OSError) as exc:
            return self._err(str(exc), path=path)
        mapping = page_to_lines(text)
        if page not in mapping:
            return self._err(
                f"page {page} not found", path=path, pages=sorted(mapping)
            )
        start, end = mapping[page]
        lines = text.splitlines()
        return json.dumps(
            {
                "ok": True,
                "path": relative_to_root(self.root, target),
                "page": page,
                "start_line": start,
                "end_line": end,
                "text": "\n".join(lines[start - 1 : end]),
            },
            ensure_ascii=False,
        )

    @beartype
    def search(self, path: str, pattern: str, *, max_matches: int = 50) -> str:
        """Find a literal substring; return the matching lines with numbers (1-based)."""
        if pattern == "":
            return self._err("empty search pattern", path=path)
        try:
            target, text = self._read(path)
        except (PathEscapeError, FileNotFoundError, OSError) as exc:
            return self._err(str(exc), path=path)
        needle = pattern.lower()
        matches: list[dict[str, Any]] = []
        remaining = 0
        for line_no, line in enumerate(text.splitlines(), 1):
            if needle in line.lower():
                if len(matches) < max_matches:
                    matches.append({"line": line_no, "text": line[:500]})
                else:
                    remaining += 1
        return json.dumps(
            {
                "ok": True,
                "path": relative_to_root(self.root, target),
                "pattern": pattern,
                "matches": matches,
                "count": len(matches),
                "remaining": remaining,
            },
            ensure_ascii=False,
        )

    @beartype
    def page_map(self, path: str) -> str:
        """Return the page map (page -> (start_line, end_line)) for a document."""
        try:
            target, text = self._read(path)
        except (PathEscapeError, FileNotFoundError, OSError) as exc:
            return self._err(str(exc), path=path)
        mapping = page_to_lines(text)
        return json.dumps(
            {
                "ok": True,
                "path": relative_to_root(self.root, target),
                "pages": {str(page): list(bounds) for page, bounds in sorted(mapping.items())},
                "total_lines": len(text.splitlines()),
            },
            ensure_ascii=False,
        )

    @beartype
    def _err(self, message: str, **fields: Any) -> str:
        """Build a JSON error response."""
        return json.dumps({"ok": False, "error": message, **fields}, ensure_ascii=False)


@beartype
def build_range_tools(root: Path) -> list[BaseTool]:
    """Build the `read_range`, `read_page`, `search_in_document`, and `page_map` tools."""
    reader = DocumentReader(root)

    @tool
    def read_range(path: str, start_line: int, end_line: int) -> str:
        """Read lines [start_line..end_line] (1-based) inside the task root."""
        return reader.read_range(path, start_line, end_line)

    @tool
    def read_page(path: str, page: int) -> str:
        """Read a document page by its page marker (a line range)."""
        return reader.read_page(path, page)

    @tool
    def search_in_document(path: str, pattern: str, max_matches: int = 50) -> str:
        """Find a substring in a document; return the line numbers and matching text."""
        return reader.search(path, pattern, max_matches=max_matches)

    @tool
    def page_map(path: str) -> str:
        """Show the document's page map (page -> start/end lines)."""
        return reader.page_map(path)

    return [read_range, read_page, search_in_document, page_map]


__all__ = [
    "DocumentReader",
    "PAGE_MARKER",
    "build_range_tools",
    "find_page_markers",
    "page_to_lines",
]
