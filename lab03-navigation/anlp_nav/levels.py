"""Детерминированное построение уровней L0/L1/L2 из файлов корпуса.

Здесь нет LLM и сети: уровни выводятся из текста файлов детерминированным кодом.
Это ядро M1 — контракты L0/L1/L2 и стабильные ID, на которые позже (M2) наложится
agentic ingestion.

Правила:

- **document_id** — стабильный ключ документа. По умолчанию выводится из
  относительного пути (`sha1`), поэтому корпус воспроизводим: тот же путь даёт тот
  же `document_id`. Передавая свой `id_resolver`, вызывающий код может подставить
  ID из каталога Lab 01 (UUID, переживающий `move`).
- **section** — секция начинается с markdown-заголовка (`#`…`######`) и длится до
  следующего заголовка; `section_id` детерминирован (`document_id` + строка).
- **fragment** — L2-фрагмент: абзац (блок строк между пустыми строками) внутри
  секции; слишком длинный блок режется на части по `max_fragment_lines`.
  `fragment_id` = `sha1(document_id + content_hash + start_line + end_line)` —
  тот же ключ, что `excerpt_id` в Lab 01.
- **summary (L1)** — описание документа из метаданных и структуры (число разделов,
  объём), а **не** цитата текста L2.

`content_hash` фрагмента и документа — SHA-256 содержимого; для `fragment_id`
используется хэш документа (версия документа), как в Lab 01.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from beartype import beartype

from anlp_agent.catalog import content_hash, excerpt_id
from anlp_core.paths import relative_to_root
from anlp_nav.schemas import CorpusDocument, DocSummary, Fragment, Section

# Расширения файлов, которые считаются документами корпуса.
DOCUMENT_SUFFIXES: tuple[str, ...] = (".md", ".txt")

# Максимальная длина L2-фрагмента в строках (длинный абзац режется на части).
DEFAULT_MAX_FRAGMENT_LINES = 40

# Резолвер document_id: путь относительно корня корпуса -> стабильный ID.
IdResolver = Callable[[str], str]


@beartype
def default_document_id(relative_path: str) -> str:
    """Детерминированный `document_id` из относительного пути документа."""
    return _sha1_hex(relative_path)[:32]


@beartype
def _sha1_hex(value: str) -> str:
    """SHA-1 hex от строки (локальный помощник для стабильных ID)."""
    return hashlib.sha1(value.encode("utf-8")).hexdigest()


@beartype
def section_id_for(document_id: str, start_line: int) -> str:
    """Стабильный `section_id` секции (по документу и первой строке)."""
    return _sha1_hex(f"{document_id}:{start_line}")[:16]


@beartype
def document_title(text: str, fallback: str) -> str:
    """Заголовок документа: первый markdown-заголовок или имя файла без расширения."""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            title = stripped.lstrip("#").strip()
            if title:
                return title
    return fallback


@beartype
def category_for(relative_path: str) -> str:
    """Категория документа: имя верхней папки в корпусе или `root`."""
    parts = Path(relative_path).parts
    if len(parts) >= 2:
        return parts[0]
    return "root"


@beartype
def split_sections(document_id: str, text: str) -> list[Section]:
    """Разбить текст на секции по markdown-заголовкам (1-based строки).

    Документ без заголовков даёт одну секцию на весь текст.
    """
    lines = text.splitlines()
    if not lines:
        return []

    heading_lines: list[int] = []
    for index, line in enumerate(lines, start=1):
        if line.lstrip().startswith("#"):
            heading_lines.append(index)

    if not heading_lines:
        return [
            Section(
                section_id=section_id_for(document_id, 1),
                title="(без заголовка)",
                start_line=1,
                end_line=len(lines),
            )
        ]

    sections: list[Section] = []
    # Текст до первого заголовка (если есть) — преамбула отдельной секцией.
    if heading_lines[0] > 1:
        sections.append(
            Section(
                section_id=section_id_for(document_id, 1),
                title="(преамбула)",
                start_line=1,
                end_line=heading_lines[0] - 1,
            )
        )
    for position, start in enumerate(heading_lines):
        end = heading_lines[position + 1] - 1 if position + 1 < len(heading_lines) else len(lines)
        title = lines[start - 1].lstrip("#").strip() or "(без заголовка)"
        sections.append(
            Section(
                section_id=section_id_for(document_id, start),
                title=title,
                start_line=start,
                end_line=end,
            )
        )
    return sections


@beartype
def _blocks(lines: list[str], start_line: int, end_line: int) -> list[tuple[int, int]]:
    """Диапазоны строк абзацев внутри [start_line..end_line].

    Пустые строки и строки-заголовки (`#…`) — разделители: заголовок секции
    принадлежит структуре L1 и не дублируется как отдельный L2-фрагмент.
    """
    blocks: list[tuple[int, int]] = []
    block_start: int | None = None
    for line_no in range(start_line, end_line + 1):
        stripped = lines[line_no - 1].strip()
        is_separator = stripped == "" or stripped.startswith("#")
        if is_separator:
            if block_start is not None:
                blocks.append((block_start, line_no - 1))
                block_start = None
        elif block_start is None:
            block_start = line_no
    if block_start is not None:
        blocks.append((block_start, end_line))
    return blocks


@beartype
def _split_long_block(
    start_line: int, end_line: int, max_lines: int
) -> list[tuple[int, int]]:
    """Разбить длинный блок на части не длиннее `max_lines` строк."""
    if end_line - start_line + 1 <= max_lines:
        return [(start_line, end_line)]
    chunks: list[tuple[int, int]] = []
    current = start_line
    while current <= end_line:
        chunk_end = min(current + max_lines - 1, end_line)
        chunks.append((current, chunk_end))
        current = chunk_end + 1
    return chunks


@beartype
def build_fragments(
    document_id: str,
    document_digest: str,
    relative_path: str,
    text: str,
    sections: Iterable[Section],
    *,
    max_fragment_lines: int = DEFAULT_MAX_FRAGMENT_LINES,
) -> list[Fragment]:
    """Построить L2-фрагменты документа (все абзацы, по порядку)."""
    lines = text.splitlines()
    fragments: list[Fragment] = []
    position = 0
    for section in sections:
        for block_start, block_end in _blocks(lines, section.start_line, section.end_line):
            for start_line, end_line in _split_long_block(block_start, block_end, max_fragment_lines):
                position += 1
                fragment_text = "\n".join(lines[start_line - 1 : end_line])
                fragments.append(
                    Fragment(
                        fragment_id=excerpt_id(document_id, document_digest, start_line, end_line),
                        document_id=document_id,
                        section_id=section.section_id,
                        path=relative_path,
                        start_line=start_line,
                        end_line=end_line,
                        text=fragment_text,
                        position=position,
                        content_hash=content_hash(fragment_text.encode("utf-8")),
                    )
                )
    return fragments


@beartype
def build_summary(
    title: str, category: str, sections: list[Section], line_count: int, fragment_count: int
) -> str:
    """Собрать L1-summary из метаданных и структуры (не цитата текста L2)."""
    titles = ", ".join(section.title for section in sections[:6])
    more = "" if len(sections) <= 6 else f" и ещё {len(sections) - 6}"
    return (
        f"Документ «{title}» (категория: {category}). "
        f"Разделов: {len(sections)} ({titles}{more}). "
        f"Объём: {line_count} строк, {fragment_count} фрагментов L2."
    )


@dataclass
class DocumentLevels:
    """Три уровня одного документа: L0-запись, L1-сводка и L2-фрагменты."""

    l0: CorpusDocument
    l1: DocSummary
    l2: list[Fragment]


@beartype
def build_document_levels(
    file_path: Path,
    root: Path,
    corpus_id: str,
    *,
    id_resolver: IdResolver = default_document_id,
    category: str | None = None,
    max_fragment_lines: int = DEFAULT_MAX_FRAGMENT_LINES,
) -> DocumentLevels:
    """Построить L0/L1/L2 для одного файла корпуса."""
    relative_path = relative_to_root(root, file_path)
    data = file_path.read_bytes()
    document_digest = content_hash(data)
    text = data.decode("utf-8")
    document_id = id_resolver(relative_path)
    if not document_id:
        raise ValueError(f"Пустой document_id для {relative_path}")

    lines = text.splitlines()
    sections = split_sections(document_id, text)
    fragments = build_fragments(
        document_id,
        document_digest,
        relative_path,
        text,
        sections,
        max_fragment_lines=max_fragment_lines,
    )
    title = document_title(text, file_path.stem)
    resolved_category = category if category is not None else category_for(relative_path)

    l0 = CorpusDocument(
        corpus_id=corpus_id,
        path=relative_path,
        title=title,
        document_id=document_id,
        content_hash=document_digest,
        category=resolved_category,
        l1_pointer=document_id,
    )
    l1 = DocSummary(
        document_id=document_id,
        title=title,
        summary=build_summary(title, resolved_category, sections, len(lines), len(fragments)),
        structure=sections,
        category=resolved_category,
        content_hash=document_digest,
    )
    return DocumentLevels(l0=l0, l1=l1, l2=fragments)


@beartype
def iter_corpus_files(
    data_dir: Path, *, exclude_dirs: tuple[str, ...] = ()
) -> list[Path]:
    """Все файлы-документы корпуса (отсортированы по относительному пути).

    `exclude_dirs` — аддитивный фильтр (по умолчанию пусто, поведение не меняется):
    файл пропускается, если любой **каталог** его относительного пути назван в
    `exclude_dirs`. Нужен Lab 04, чтобы служебная папка отчётов `_reports/` не
    попадала во входные данные анализа (ТЗ Lab 04:509).
    """
    if not data_dir.exists():
        return []
    excluded = set(exclude_dirs)
    files: list[Path] = []
    for path in data_dir.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in DOCUMENT_SUFFIXES:
            continue
        if excluded:
            directories = Path(relative_to_root(data_dir, path)).parts[:-1]
            if excluded.intersection(directories):
                continue
        files.append(path)
    return sorted(files, key=lambda path: relative_to_root(data_dir, path))


@dataclass
class CorpusLevels:
    """Построенные уровни всего корпуса."""

    l0: list[CorpusDocument]
    l1: list[DocSummary]
    l2: list[Fragment]


@beartype
def build_corpus_levels(
    data_dir: Path,
    corpus_id: str,
    *,
    id_resolver: IdResolver = default_document_id,
    max_fragment_lines: int = DEFAULT_MAX_FRAGMENT_LINES,
    exclude_dirs: tuple[str, ...] = (),
) -> CorpusLevels:
    """Построить L0/L1/L2 по всем документам корпуса (детерминированно).

    `exclude_dirs` (по умолчанию пусто) пробрасывается в `iter_corpus_files`: Lab 04
    исключает служебную папку отчётов `_reports/` из входных данных анализа.
    """
    l0: list[CorpusDocument] = []
    l1: list[DocSummary] = []
    l2: list[Fragment] = []
    for file_path in iter_corpus_files(data_dir, exclude_dirs=exclude_dirs):
        levels = build_document_levels(
            file_path,
            data_dir,
            corpus_id,
            id_resolver=id_resolver,
            max_fragment_lines=max_fragment_lines,
        )
        l0.append(levels.l0)
        l1.append(levels.l1)
        l2.extend(levels.l2)
    return CorpusLevels(l0=l0, l1=l1, l2=l2)


@beartype
def validate_levels(levels: CorpusLevels) -> None:
    """Проверить целостность уровней: ID, позиции, ссылки, уникальность.

    Поднимает `ValueError` при нарушении контракта. Используется тестами и как
    предохранитель после agentic ingestion (M2): агент не должен ломать ID/позиции.
    """
    document_ids = {doc.document_id for doc in levels.l0}
    if len(document_ids) != len(levels.l0):
        raise ValueError("Повторяющийся document_id в L0")
    summary_ids = {summary.document_id for summary in levels.l1}
    if summary_ids != document_ids:
        raise ValueError("L0 и L1 расходятся по document_id")
    if len(levels.l1) != len(levels.l0):
        raise ValueError("Число записей L0 и L1 не совпадает")

    structure: dict[str, set[str]] = {
        summary.document_id: {section.section_id for section in summary.structure}
        for summary in levels.l1
    }
    for summary in levels.l1:
        for section in summary.structure:
            if section.start_line > section.end_line:
                raise ValueError(f"Секция {section.section_id}: start_line > end_line")

    seen_fragments: set[str] = set()
    positions: dict[str, list[int]] = {}
    for fragment in levels.l2:
        if fragment.document_id not in document_ids:
            raise ValueError(f"Фрагмент {fragment.fragment_id} ссылается на неизвестный документ")
        if fragment.section_id not in structure[fragment.document_id]:
            raise ValueError(f"Фрагмент {fragment.fragment_id} ссылается на неизвестную секцию")
        if fragment.start_line > fragment.end_line:
            raise ValueError(f"Фрагмент {fragment.fragment_id}: start_line > end_line")
        expected = excerpt_id(
            fragment.document_id, _document_digest(levels, fragment.document_id),
            fragment.start_line, fragment.end_line,
        )
        if fragment.fragment_id != expected:
            raise ValueError(f"fragment_id не воспроизводится: {fragment.fragment_id}")
        if fragment.fragment_id in seen_fragments:
            raise ValueError(f"Повторяющийся fragment_id: {fragment.fragment_id}")
        seen_fragments.add(fragment.fragment_id)
        positions.setdefault(fragment.document_id, []).append(fragment.position)

    for document_id, numbers in positions.items():
        if sorted(numbers) != list(range(1, len(numbers) + 1)):
            raise ValueError(f"Позиции фрагментов документа {document_id} не 1..N")


@beartype
def _document_digest(levels: CorpusLevels, document_id: str) -> str:
    """content_hash документа из L0 (для воспроизведения fragment_id)."""
    for doc in levels.l0:
        if doc.document_id == document_id:
            return doc.content_hash
    raise ValueError(f"Документ {document_id} отсутствует в L0")
