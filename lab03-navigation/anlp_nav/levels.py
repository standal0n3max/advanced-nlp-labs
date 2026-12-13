"""Deterministic construction of the L0/L1/L2 levels from corpus files.

There is no LLM and no network here: the levels are derived from the file text by
deterministic code. This is the core of the lab — the L0/L1/L2 contracts and stable
IDs that agentic ingestion later builds on.

Rules:

- **document_id** — a stable document key. By default it is derived from the relative
  path (`sha1`), so the corpus is reproducible: the same path yields the same
  `document_id`. By passing its own `id_resolver`, the caller can substitute an ID from
  the Lab 01 catalog (a UUID that survives a `move`).
- **section** — a section starts at a markdown heading (`#`...`######`) and lasts until
  the next heading; `section_id` is deterministic (`document_id` + line).
- **fragment** — an L2 fragment: a paragraph (a block of lines between blank lines)
  inside a section; an over-long block is cut into parts by `max_fragment_lines`.
  `fragment_id` = `sha1(document_id + content_hash + start_line + end_line)` — the same
  key as Lab 01's `excerpt_id`.
- **summary (L1)** — a document description built from metadata and structure (section
  count, size), **not** a quote of the L2 text.

A fragment's and a document's `content_hash` is the SHA-256 of the content; `fragment_id`
uses the document hash (the document version), as in Lab 01.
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

# File extensions treated as corpus documents.
DOCUMENT_SUFFIXES: tuple[str, ...] = (".md", ".txt")

# The maximum L2 fragment length in lines (a long paragraph is cut into parts).
DEFAULT_MAX_FRAGMENT_LINES = 40

# A document_id resolver: a path relative to the corpus root -> a stable ID.
IdResolver = Callable[[str], str]


@beartype
def default_document_id(relative_path: str) -> str:
    """A deterministic `document_id` from the document's relative path."""
    return _sha1_hex(relative_path)[:32]


@beartype
def _sha1_hex(value: str) -> str:
    """SHA-1 hex of a string (a local helper for stable IDs)."""
    return hashlib.sha1(value.encode("utf-8")).hexdigest()


@beartype
def section_id_for(document_id: str, start_line: int) -> str:
    """A stable `section_id` (from the document and the first line)."""
    return _sha1_hex(f"{document_id}:{start_line}")[:16]


@beartype
def document_title(text: str, fallback: str) -> str:
    """The document title: the first markdown heading or the file name without extension."""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            title = stripped.lstrip("#").strip()
            if title:
                return title
    return fallback


@beartype
def category_for(relative_path: str) -> str:
    """The document category: the top folder name in the corpus, or `root`."""
    parts = Path(relative_path).parts
    if len(parts) >= 2:
        return parts[0]
    return "root"


@beartype
def split_sections(document_id: str, text: str) -> list[Section]:
    """Split the text into sections by markdown headings (1-based lines).

    A document without headings yields one section for the whole text.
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
    # Text before the first heading (if any) — a preamble as its own section.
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
    """The line ranges of paragraphs inside [start_line..end_line].

    Blank lines and heading lines (`#...`) are separators: a section heading belongs to
    the L1 structure and is not duplicated as a separate L2 fragment.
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
    """Split a long block into parts no longer than `max_lines` lines."""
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
    """Build the document's L2 fragments (every paragraph, in order)."""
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
    """Assemble the L1 summary from metadata and structure (not a quote of the L2 text)."""
    titles = ", ".join(section.title for section in sections[:6])
    more = "" if len(sections) <= 6 else f" и ещё {len(sections) - 6}"
    return (
        f"Документ «{title}» (категория: {category}). "
        f"Разделов: {len(sections)} ({titles}{more}). "
        f"Объём: {line_count} строк, {fragment_count} фрагментов L2."
    )


@dataclass
class DocumentLevels:
    """The three levels of one document: an L0 record, an L1 summary, and L2 fragments."""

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
    """Build L0/L1/L2 for one corpus file."""
    relative_path = relative_to_root(root, file_path)
    data = file_path.read_bytes()
    document_digest = content_hash(data)
    text = data.decode("utf-8")
    document_id = id_resolver(relative_path)
    if not document_id:
        raise ValueError(f"Empty document_id for {relative_path}")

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
    """All corpus document files (sorted by relative path).

    `exclude_dirs` is an additive filter (empty by default, behavior unchanged): a file
    is skipped if any **directory** in its relative path is named in `exclude_dirs`.
    Lab 04 uses it to keep the service reports folder `_reports/` out of the analysis
    input data.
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
    """The built levels of the whole corpus."""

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
    """Build L0/L1/L2 across all corpus documents (deterministically).

    `exclude_dirs` (empty by default) is passed through to `iter_corpus_files`: Lab 04
    excludes the service reports folder `_reports/` from the analysis input data.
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
    """Check the integrity of the levels: IDs, positions, references, uniqueness.

    Raises `ValueError` on a contract violation. It is used by tests and as a safeguard
    after agentic ingestion: the agent must not break IDs or positions.
    """
    document_ids = {doc.document_id for doc in levels.l0}
    if len(document_ids) != len(levels.l0):
        raise ValueError("Duplicate document_id in L0")
    summary_ids = {summary.document_id for summary in levels.l1}
    if summary_ids != document_ids:
        raise ValueError("L0 and L1 disagree on document_id")
    if len(levels.l1) != len(levels.l0):
        raise ValueError("The number of L0 and L1 records does not match")

    structure: dict[str, set[str]] = {
        summary.document_id: {section.section_id for section in summary.structure}
        for summary in levels.l1
    }
    for summary in levels.l1:
        for section in summary.structure:
            if section.start_line > section.end_line:
                raise ValueError(f"Section {section.section_id}: start_line > end_line")

    seen_fragments: set[str] = set()
    positions: dict[str, list[int]] = {}
    for fragment in levels.l2:
        if fragment.document_id not in document_ids:
            raise ValueError(f"Fragment {fragment.fragment_id} references an unknown document")
        if fragment.section_id not in structure[fragment.document_id]:
            raise ValueError(f"Fragment {fragment.fragment_id} references an unknown section")
        if fragment.start_line > fragment.end_line:
            raise ValueError(f"Fragment {fragment.fragment_id}: start_line > end_line")
        expected = excerpt_id(
            fragment.document_id, _document_digest(levels, fragment.document_id),
            fragment.start_line, fragment.end_line,
        )
        if fragment.fragment_id != expected:
            raise ValueError(f"fragment_id does not reproduce: {fragment.fragment_id}")
        if fragment.fragment_id in seen_fragments:
            raise ValueError(f"Duplicate fragment_id: {fragment.fragment_id}")
        seen_fragments.add(fragment.fragment_id)
        positions.setdefault(fragment.document_id, []).append(fragment.position)

    for document_id, numbers in positions.items():
        if sorted(numbers) != list(range(1, len(numbers) + 1)):
            raise ValueError(f"Fragment positions of document {document_id} are not 1..N")


@beartype
def _document_digest(levels: CorpusLevels, document_id: str) -> str:
    """The document content_hash from L0 (to reproduce fragment_id)."""
    for doc in levels.l0:
        if doc.document_id == document_id:
            return doc.content_hash
    raise ValueError(f"Document {document_id} is missing from L0")
