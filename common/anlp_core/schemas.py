"""Lab 01 data schemas: the document catalog and Elasticsearch excerpts.

These contracts are the foundation for Lab 03: a match in Elasticsearch maps back
to the source file, its folder, and neighboring lines.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

IndexingStatus = Literal["indexed", "pending", "error", "empty"]


class CatalogDocument(BaseModel):
    """An entry of the service catalog (`workspace/catalog.json`).

    `document_id` is a stable UUID: it is not derived from the path and survives a
    `move`. `content_hash` is the hash of the content (not of the name or path); it
    is preserved on a move.
    """

    model_config = ConfigDict(extra="forbid")

    document_id: str
    original_path: str
    current_path: str
    title: str
    category: str
    content_hash: str
    indexing_status: IndexingStatus = "pending"


class Excerpt(BaseModel):
    """An excerpt: an exact fragment of the source text with line references.

    `excerpt_id` is a stable key for a line range within one document version:
    re-indexing the same lines reuses the same key (deduplication).
    """

    model_config = ConfigDict(extra="forbid")

    excerpt_id: str
    document_id: str
    current_path: str
    title: str
    category: str
    text: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    content_hash: str
    indexed_at: datetime
