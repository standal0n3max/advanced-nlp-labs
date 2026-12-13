"""M1: детерминированное построение L0/L1/L2 и валидация контрактов."""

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


DOC = """# Заголовок документа

Вводный абзац без заголовка.

## Первый раздел

Абзац первый раздела.

Абзац второй раздела.

## Второй раздел

Ещё один абзац.
"""


def test_document_id_is_deterministic_and_path_based() -> None:
    """document_id стабилен и зависит от относительного пути."""
    first = default_document_id("storage/01-replication.md")
    second = default_document_id("storage/01-replication.md")
    other = default_document_id("storage/02-sharding.md")
    assert first == second
    assert first != other
    assert len(first) == 32


def test_build_levels_from_single_document(tmp_path: Path) -> None:
    """L0/L1/L2 одного документа: секции, фрагменты, позиции, ссылки."""
    file_path = _write(tmp_path, "topic/doc.md", DOC)
    levels = build_document_levels(file_path, tmp_path, CORPUS_ID)

    assert isinstance(levels.l0, CorpusDocument)
    assert isinstance(levels.l1, DocSummary)
    assert all(isinstance(fragment, Fragment) for fragment in levels.l2)

    assert levels.l0.title == "Заголовок документа"
    assert levels.l0.category == "topic"
    assert levels.l0.l1_pointer == levels.l0.document_id
    assert levels.l0.path == "topic/doc.md"

    # Секции: 3 заголовка (документ начинается с заголовка — преамбулы нет).
    assert len(levels.l1.structure) == 3
    assert [section.title for section in levels.l1.structure] == [
        "Заголовок документа",
        "Первый раздел",
        "Второй раздел",
    ]

    # 4 абзаца -> 4 фрагмента с позициями 1..4.
    assert [fragment.position for fragment in levels.l2] == [1, 2, 3, 4]
    assert all(fragment.document_id == levels.l0.document_id for fragment in levels.l2)
    section_ids = {section.section_id for section in levels.l1.structure}
    assert all(fragment.section_id in section_ids for fragment in levels.l2)


def test_fragment_id_matches_lab01_excerpt_id(tmp_path: Path) -> None:
    """fragment_id воспроизводится по формуле Lab 01 (совместимость ключей)."""
    file_path = _write(tmp_path, "doc.md", DOC)
    levels = build_document_levels(file_path, tmp_path, CORPUS_ID)
    fragment = levels.l2[0]
    expected = excerpt_id(
        levels.l0.document_id, levels.l0.content_hash, fragment.start_line, fragment.end_line
    )
    assert fragment.fragment_id == expected


def test_rebuild_is_stable(tmp_path: Path) -> None:
    """Повторное построение даёт те же ID (воспроизводимость и дедуп)."""
    _write(tmp_path, "a/doc.md", DOC)
    first = build_corpus_levels(tmp_path, CORPUS_ID)
    second = build_corpus_levels(tmp_path, CORPUS_ID)
    assert [doc.document_id for doc in first.l0] == [doc.document_id for doc in second.l0]
    assert [frag.fragment_id for frag in first.l2] == [frag.fragment_id for frag in second.l2]


def test_long_paragraph_is_split(tmp_path: Path) -> None:
    """Длинный абзац режется на фрагменты не длиннее лимита."""
    body = "\n".join(f"строка {index}" for index in range(1, 101))
    file_path = _write(tmp_path, "long.md", f"# Док\n\n{body}\n")
    levels = build_document_levels(file_path, tmp_path, CORPUS_ID, max_fragment_lines=40)
    assert len(levels.l2) == 3
    assert all(fragment.end_line - fragment.start_line + 1 <= 40 for fragment in levels.l2)
    # Позиции непрерывны 1..3.
    assert [fragment.position for fragment in levels.l2] == [1, 2, 3]


def test_document_without_headings(tmp_path: Path) -> None:
    """Документ без заголовков даёт одну секцию на весь текст."""
    file_path = _write(tmp_path, "plain.md", "Просто текст.\n\nВторой абзац.\n")
    levels = build_document_levels(file_path, tmp_path, CORPUS_ID)
    assert len(levels.l1.structure) == 1
    assert levels.l1.structure[0].title == "(без заголовка)"
    assert len(levels.l2) == 2


def test_exclude_dirs_filters_corpus(tmp_path: Path) -> None:
    """Аддитивный `exclude_dirs` исключает служебные каталоги из корпуса.

    По умолчанию (пустой кортеж) поведение не меняется; с `("_reports",)` файлы
    отчётов не попадают в L0/L1/L2 — Lab 04 держит отчёты вне входных данных анализа.
    """
    _write(tmp_path, "topic/doc.md", DOC)
    _write(tmp_path, "_reports/topics_2026.md", "# Отчёт\n\nТема.\n")

    with_reports = build_corpus_levels(tmp_path, CORPUS_ID)
    assert {doc.path for doc in with_reports.l0} == {"topic/doc.md", "_reports/topics_2026.md"}

    without_reports = build_corpus_levels(tmp_path, CORPUS_ID, exclude_dirs=("_reports",))
    assert {doc.path for doc in without_reports.l0} == {"topic/doc.md"}
    assert all("_reports" not in fragment.path for fragment in without_reports.l2)


def test_iter_corpus_files_exclude_dirs(tmp_path: Path) -> None:
    """`iter_corpus_files` пропускает файлы из исключённых каталогов."""
    _write(tmp_path, "a.md", "# A\n")
    _write(tmp_path, "_reports/b.md", "# B\n")
    _write(tmp_path, "sub/_reports/c.md", "# C\n")

    assert len(iter_corpus_files(tmp_path)) == 3
    kept = iter_corpus_files(tmp_path, exclude_dirs=("_reports",))
    assert [path.name for path in kept] == ["a.md"]


def test_empty_document(tmp_path: Path) -> None:
    """Пустой документ не даёт фрагментов, но даёт L0/L1."""
    file_path = _write(tmp_path, "empty.md", "")
    levels = build_document_levels(file_path, tmp_path, CORPUS_ID)
    assert levels.l2 == []
    assert levels.l0.title == "empty"
    assert "0 фрагментов" in levels.l1.summary


def test_validate_levels_accepts_corpus(corpus_dir: Path) -> None:
    """Валидация проходит на сгенерированном корпусе."""
    levels = build_corpus_levels(corpus_dir, CORPUS_ID)
    validate_levels(levels)
    assert len(levels.l0) >= 40
    assert len(levels.l2) >= 200


def test_validate_levels_rejects_unknown_document(corpus_dir: Path) -> None:
    """Фрагмент с неизвестным document_id отклоняется валидатором."""
    levels = build_corpus_levels(corpus_dir, CORPUS_ID)
    broken = levels.l2[0].model_copy(update={"document_id": "нет-такого"})
    levels.l2[0] = broken
    with pytest.raises(ValueError):
        validate_levels(levels)


def test_validate_levels_rejects_bad_fragment_id(corpus_dir: Path) -> None:
    """Подделанный fragment_id не воспроизводится — ошибка валидации."""
    levels = build_corpus_levels(corpus_dir, CORPUS_ID)
    levels.l2[0] = levels.l2[0].model_copy(update={"fragment_id": "deadbeef"})
    with pytest.raises(ValueError):
        validate_levels(levels)
