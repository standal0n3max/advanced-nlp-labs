"""Выборочное чтение больших документов: диапазоны строк и поиск по тексту.

ТЗ Lab 02 («Add selective reading»): читаем диапазоны строк/страниц и ищем по
полному тексту, сохраняя `document_id`, `content_hash` и диапазон; возвращаемся к
найденным фрагментам. Документ на 500+ страниц нельзя вставлять в промпт целиком.

Page-маркеры: строки вида `[[page N]]`, `=== Page N ===`, `--- page N ---` или
`[стр. N]` сопоставляются с номерами строк, чтобы вернуть «страницу» как диапазон.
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

# Регулярное выражение для page-маркеров в тексте.
PAGE_MARKER = re.compile(
    r"^\s*(?:\[\[\s*page\s+(\d+)\s*\]\]|===\s*page\s+(\d+)\s*===|---\s*page\s+(\d+)\s*---|\[\s*(?:стр|page)\.?\s*(\d+)\s*\])",
    re.IGNORECASE,
)


@beartype
def find_page_markers(text: str) -> list[tuple[int, int]]:
    """Найти page-маркеры: список (page_number, line_number) (1-based строки)."""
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
    """Карта page -> (start_line, end_line) по маркерам документа."""
    markers = find_page_markers(text)
    result: dict[int, tuple[int, int]] = {}
    total = len(text.splitlines())
    for index, (page, start) in enumerate(markers):
        end = markers[index + 1][1] - 1 if index + 1 < len(markers) else total
        result[page] = (start, end)
    return result


@dataclass
class DocumentReader:
    """Чтение диапазонов и поиск по документам внутри корня задачи."""

    root: Path

    def _read(self, path: str) -> tuple[Path, str]:
        """Прочитать файл внутри корня (ошибки — как исключение)."""
        target = safe_path(self.root, path, must_exist=True)
        if not target.is_file():
            raise FileNotFoundError(f"Не файл: {path}")
        return target, target.read_text(encoding="utf-8", errors="replace")

    @beartype
    def read_range(self, path: str, start_line: int, end_line: int) -> str:
        """Прочитать строки [start_line..end_line] (1-based); 0 в end — до конца."""
        if start_line < 1:
            return self._err("start_line должен быть >= 1", path=path)
        try:
            target, text = self._read(path)
        except (PathEscapeError, FileNotFoundError, OSError) as exc:
            return self._err(str(exc), path=path)
        lines = text.splitlines()
        last = end_line if end_line > 0 else len(lines)
        if last < start_line:
            return self._err("end_line меньше start_line", path=path)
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
        """Прочитать «страницу» по page-маркеру (диапазон строк)."""
        try:
            target, text = self._read(path)
        except (PathEscapeError, FileNotFoundError, OSError) as exc:
            return self._err(str(exc), path=path)
        mapping = page_to_lines(text)
        if page not in mapping:
            return self._err(
                f"page {page} не найдена", path=path, pages=sorted(mapping)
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
        """Найти литеральную подстроку; вернуть строки с номерами (1-based)."""
        if pattern == "":
            return self._err("Пустой шаблон поиска", path=path)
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
        """Вернуть карту page -> (start_line, end_line) для документа."""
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
        """Собрать JSON-ответ об ошибке."""
        return json.dumps({"ok": False, "error": message, **fields}, ensure_ascii=False)


@beartype
def build_range_tools(root: Path) -> list[BaseTool]:
    """Собрать инструменты `read_range`, `read_page`, `search_in_document`, `page_map`."""
    reader = DocumentReader(root)

    @tool
    def read_range(path: str, start_line: int, end_line: int) -> str:
        """Прочитать строки [start_line..end_line] (1-based) внутри корня задачи."""
        return reader.read_range(path, start_line, end_line)

    @tool
    def read_page(path: str, page: int) -> str:
        """Прочитать страницу документа по page-маркеру (диапазон строк)."""
        return reader.read_page(path, page)

    @tool
    def search_in_document(path: str, pattern: str, max_matches: int = 50) -> str:
        """Найти подстроку в документе; вернуть номера строк и текст совпадений."""
        return reader.search(path, pattern, max_matches=max_matches)

    @tool
    def page_map(path: str) -> str:
        """Показать карту страниц документа (page -> start/end строк)."""
        return reader.page_map(path)

    return [read_range, read_page, search_in_document, page_map]


__all__ = [
    "DocumentReader",
    "PAGE_MARKER",
    "build_range_tools",
    "find_page_markers",
    "page_to_lines",
]
