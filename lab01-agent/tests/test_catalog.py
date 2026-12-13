"""Контракты каталога, дедупликации выдержек и ленивой загрузки навыков."""

from __future__ import annotations

from pathlib import Path

from anlp_agent.catalog import Catalog, content_hash, excerpt_id
from anlp_core.skills import build_skill_tool, skills_metadata


def _prepare_workspace(tmp_path: Path) -> Path:
    """Создать workspace с input/data и одним документом."""
    (tmp_path / "input").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "input" / "note.md").write_text("hello\nworld\n", encoding="utf-8")
    return tmp_path


def test_content_hash_stable_and_content_based(tmp_path: Path) -> None:
    """Хэш зависит от содержимого, а не от пути/имени."""
    file_a = tmp_path / "a.md"
    file_b = tmp_path / "b.md"
    file_a.write_text("same", encoding="utf-8")
    file_b.write_text("same", encoding="utf-8")
    assert content_hash(file_a.read_bytes()) == content_hash(file_b.read_bytes())
    file_b.write_text("different", encoding="utf-8")
    assert content_hash(file_a.read_bytes()) != content_hash(file_b.read_bytes())


def test_excerpt_id_dedup_key() -> None:
    """Одинаковые диапазоны одной версии документа дают один ключ."""
    first = excerpt_id("doc", "hash", 1, 3)
    second = excerpt_id("doc", "hash", 1, 3)
    other_range = excerpt_id("doc", "hash", 1, 4)
    assert first == second
    assert first != other_range


def test_catalog_register_and_move_preserves_identity(tmp_path: Path) -> None:
    """document_id и content_hash переживают move; current_path обновляется."""
    root = _prepare_workspace(tmp_path)
    catalog = Catalog(root_override=root)
    original = root / "input" / "note.md"
    doc = catalog.register(original, title="Note", category="notes")
    assert doc.indexing_status == "pending"
    assert doc.current_path == "input/note.md"

    moved = root / "data" / "notes" / "note.md"
    moved.parent.mkdir(parents=True)
    original.replace(moved)
    updated = catalog.update_path_after_move(doc.document_id, moved)
    assert updated is not None
    assert updated.document_id == doc.document_id
    assert updated.content_hash == doc.content_hash
    assert updated.current_path == "data/notes/note.md"
    assert updated.original_path == "input/note.md"


def test_catalog_empty_file_status(tmp_path: Path) -> None:
    """Пустой файл регистрируется со статусом empty."""
    root = _prepare_workspace(tmp_path)
    empty = root / "input" / "empty.md"
    empty.write_text("", encoding="utf-8")
    catalog = Catalog(root_override=root)
    doc = catalog.register(empty, title="Empty", category="misc")
    assert doc.indexing_status == "empty"


def test_catalog_set_status(tmp_path: Path) -> None:
    """Статус индексации обновляется по document_id."""
    root = _prepare_workspace(tmp_path)
    catalog = Catalog(root_override=root)
    doc = catalog.register(root / "input" / "note.md", title="N", category="notes")
    catalog.set_status(doc.document_id, "indexed")
    reloaded = catalog.load()[doc.document_id]
    assert reloaded.indexing_status == "indexed"


def test_catalog_survives_corrupt_file(tmp_path: Path) -> None:
    """Битый catalog.json не роняет инструменты (возвращается пустой каталог)."""
    root = _prepare_workspace(tmp_path)
    catalog = Catalog(root_override=root)
    catalog.path.write_text("{ not json", encoding="utf-8")
    assert catalog.load() == {}


def test_skills_metadata_and_lazy_load() -> None:
    """Метаданные навыков содержат description; load_skill отдаёт полный текст."""
    metadata = dict(skills_metadata())
    assert "organize_files" in metadata
    assert "index_excerpts" in metadata
    assert metadata["organize_files"]

    tool = build_skill_tool()
    full_text = str(tool.invoke({"name": "organize_files"}))
    assert "## Procedure" in full_text
    missing = str(tool.invoke({"name": "no_such_skill"}))
    assert missing.startswith("ERROR")

