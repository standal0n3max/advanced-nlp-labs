"""Pydantic schemas for the Lab 03 levels: L0 (catalog), L1 (summary/structure), L2 (fragments).

The contracts are fixed by the lab plan ("Data contracts (L0/L1/L2)"):

- **L0** — a paginable corpus listing: path, title, `document_id`, `content_hash`,
  category, and a pointer to L1.
- **L1** — a document summary and structure (sections with line-range references);
  `summary` describes the document, it is not an L2 quote.
- **L2** — every text fragment with exact line positions; `fragment_id` is compatible
  with Lab 01's `excerpt_id`.

`embedding` is filled in later (during indexing, `index.py`) and is absent by default —
building the levels is deterministic and needs no LLM or network.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class Section(BaseModel):
    """A document section: title and line range (1-based, inclusive)."""

    model_config = ConfigDict(extra="forbid")

    section_id: str
    title: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)


class CorpusDocument(BaseModel):
    """An L0 record — the corpus listing (complete, paginable)."""

    model_config = ConfigDict(extra="forbid")

    corpus_id: str
    path: str
    title: str
    document_id: str
    content_hash: str
    category: str
    l1_pointer: str


class DocSummary(BaseModel):
    """An L1 record — a document summary and structure (guides L2 reading)."""

    model_config = ConfigDict(extra="forbid")

    document_id: str
    title: str
    summary: str
    structure: list[Section]
    category: str
    content_hash: str
    embedding: list[float] | None = None


class Fragment(BaseModel):
    """An L2 record — an exact text fragment with its position and section reference."""

    model_config = ConfigDict(extra="forbid")

    fragment_id: str
    document_id: str
    section_id: str
    path: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    text: str
    position: int = Field(ge=1)
    content_hash: str
    embedding: list[float] | None = None
