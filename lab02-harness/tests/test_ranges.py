"""Тесты выборочного чтения: диапазоны строк, page-маркеры, поиск по документу."""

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

# Документ с явными page-маркерами для проверки маппинга.
DOC = """[[page 1]]
Начало документа.
Факт начала: поиск начинается с индекса.

[[page 2]]
Середина документа.
Факт середины: ранжирование по BM25.

[[page 3]]
Конец документа.
Факт конца: гибридный поиск.
"""


def _reader(tmp_path: Path) -> DocumentReader:
    """Создать читатель с одним документом во временном корне."""
    (tmp_path / "doc.md").write_text(DOC, encoding="utf-8")
    return DocumentReader(tmp_path)


def test_find_page_markers() -> None:
    """Маркеры страниц находятся с номерами строк (1-based)."""
    markers = find_page_markers(DOC)
    assert markers == [(1, 1), (2, 5), (3, 9)]


def test_page_to_lines_mapping() -> None:
    """Каждая страница маппится в диапазон строк до следующего маркера."""
    mapping = page_to_lines(DOC)
    assert mapping[1] == (1, 4)
    assert mapping[2] == (5, 8)
    assert mapping[3] == (9, 11)


def test_read_range_returns_lines(tmp_path: Path) -> None:
    """read_range возвращает запрошенные строки с метаданными."""
    reader = _reader(tmp_path)
    payload = json.loads(reader.read_range("doc.md", 2, 3))
    assert payload["ok"] is True
    assert payload["start_line"] == 2
    assert "Начало документа." in payload["text"]
    assert payload["total_lines"] == 11


def test_read_range_rejects_bad_bounds(tmp_path: Path) -> None:
    """Некорректные границы диапазона отклоняются."""
    reader = _reader(tmp_path)
    assert json.loads(reader.read_range("doc.md", 0, 3))["ok"] is False
    assert json.loads(reader.read_range("doc.md", 5, 3))["ok"] is False


def test_read_range_escapes_root(tmp_path: Path) -> None:
    """Побег за корень отклоняется."""
    reader = _reader(tmp_path)
    payload = json.loads(reader.read_range("../secret.md", 1, 1))
    assert payload["ok"] is False


def test_read_page_by_marker(tmp_path: Path) -> None:
    """Страница читается по маркеру как диапазон строк."""
    reader = _reader(tmp_path)
    payload = json.loads(reader.read_page("doc.md", 2))
    assert payload["ok"] is True
    assert "Факт середины" in payload["text"]
    assert payload["start_line"] == 5


def test_read_page_missing(tmp_path: Path) -> None:
    """Несуществующая страница даёт понятную ошибку."""
    reader = _reader(tmp_path)
    payload = json.loads(reader.read_page("doc.md", 99))
    assert payload["ok"] is False
    assert payload["pages"] == [1, 2, 3]


def test_search_in_document(tmp_path: Path) -> None:
    """Поиск по документу возвращает номера строк совпадений."""
    reader = _reader(tmp_path)
    payload = json.loads(reader.search("doc.md", "факт"))
    assert payload["ok"] is True
    assert payload["count"] == 3
    assert [match["line"] for match in payload["matches"]] == [3, 7, 11]


def test_search_empty_pattern(tmp_path: Path) -> None:
    """Пустой шаблон отклоняется."""
    reader = _reader(tmp_path)
    assert json.loads(reader.search("doc.md", ""))["ok"] is False


def test_page_map(tmp_path: Path) -> None:
    """page_map возвращает карту страниц документа."""
    reader = _reader(tmp_path)
    payload = json.loads(reader.page_map("doc.md"))
    assert payload["ok"] is True
    assert payload["pages"]["2"] == [5, 8]


def test_build_range_tools_names(tmp_path: Path) -> None:
    """Собранные инструменты имеют ожидаемые имена."""
    tools = build_range_tools(tmp_path)
    names = {tool.name for tool in tools}
    assert names == {"read_range", "read_page", "search_in_document", "page_map"}


def test_build_range_tools_invoke(tmp_path: Path) -> None:
    """Инструмент read_page работает через invoke."""
    tools = {tool.name: tool for tool in build_range_tools(tmp_path)}
    (tmp_path / "doc.md").write_text(DOC, encoding="utf-8")
    raw: Any = tools["read_page"].invoke({"path": "doc.md", "page": 1})
    payload = json.loads(raw)
    assert payload["ok"] is True
    assert "Факт начала" in payload["text"]
