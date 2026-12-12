"""Pydantic-схемы уровней Lab 03: L0 (каталог), L1 (summary/структура), L2 (фрагменты).

Контракты зафиксированы в плане лабы («Контракты данных (L0/L1/L2)»):

- **L0** — пагинируемый листинг корпуса: путь, заголовок, `document_id`,
  `content_hash`, категория и указатель на L1.
- **L1** — сводка документа и структура (секции со ссылками на диапазоны строк);
  `summary` — не цитата L2, а описание документа.
- **L2** — все фрагменты текста с точными позициями строк; `fragment_id`
  совместим с `excerpt_id` Lab 01.

`embedding` заполняется позже (при индексации, M1 `index.py`) и по умолчанию
отсутствует — построение уровней детерминировано и не требует LLM/сети.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class Section(BaseModel):
    """Секция документа: заголовок и диапазон строк (1-based, включительно)."""

    model_config = ConfigDict(extra="forbid")

    section_id: str
    title: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)


class CorpusDocument(BaseModel):
    """Запись L0 — листинг корпуса (полный, пагинируемый)."""

    model_config = ConfigDict(extra="forbid")

    corpus_id: str
    path: str
    title: str
    document_id: str
    content_hash: str
    category: str
    l1_pointer: str


class DocSummary(BaseModel):
    """Запись L1 — сводка и структура документа (направляет чтение L2)."""

    model_config = ConfigDict(extra="forbid")

    document_id: str
    title: str
    summary: str
    structure: list[Section]
    category: str
    content_hash: str
    embedding: list[float] | None = None


class Fragment(BaseModel):
    """Запись L2 — точный фрагмент текста с позицией и ссылкой на секцию."""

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
