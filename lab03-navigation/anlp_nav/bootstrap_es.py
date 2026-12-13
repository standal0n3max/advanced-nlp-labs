"""L0/L1/L2 index mappings in Elasticsearch (through `anlp_core.es.ensure_index`).

- **L0** (`anlp_l0`) — the corpus catalog: text/keyword fields only, no vectors.
- **L1** (`anlp_l1`) — the document summary and structure + `dense_vector` (dims from
  settings, `index=true`, `similarity=cosine`) for vector search over summary/structure.
- **L2** (`anlp_l2`) — text fragments + `dense_vector` for vector search.

Creation is idempotent: `ensure_index` leaves an existing index untouched. To recreate
from scratch, delete the indexes (`curl -X DELETE`) — see the README.
"""

from __future__ import annotations

from typing import Any

from beartype import beartype

from anlp_core.es import ensure_index
from anlp_nav.config import NavSettings, nav_settings

# The default text-field type (standard analyzer; grep uses the keyword field).
_TEXT = {"type": "text"}


@beartype
def l0_mapping() -> dict[str, Any]:
    """The L0 mapping: the corpus catalog (no vectors)."""
    return {
        "properties": {
            "corpus_id": {"type": "keyword"},
            "path": {"type": "keyword"},
            "title": _TEXT,
            "document_id": {"type": "keyword"},
            "content_hash": {"type": "keyword"},
            "category": {"type": "keyword"},
            "l1_pointer": {"type": "keyword"},
        }
    }


@beartype
def _vector_field(dim: int) -> dict[str, Any]:
    """A dense_vector field for cosine kNN search."""
    return {
        "type": "dense_vector",
        "dims": dim,
        "index": True,
        "similarity": "cosine",
    }


@beartype
def l1_mapping(dim: int) -> dict[str, Any]:
    """The L1 mapping: summary/structure + embedding (dense_vector)."""
    return {
        "properties": {
            "document_id": {"type": "keyword"},
            "title": _TEXT,
            "summary": _TEXT,
            "structure": {
                "type": "nested",
                "properties": {
                    "section_id": {"type": "keyword"},
                    "title": _TEXT,
                    "start_line": {"type": "integer"},
                    "end_line": {"type": "integer"},
                },
            },
            "category": {"type": "keyword"},
            "content_hash": {"type": "keyword"},
            "embedding": _vector_field(dim),
        }
    }


@beartype
def l2_mapping(dim: int) -> dict[str, Any]:
    """The L2 mapping: text fragments + embedding (dense_vector)."""
    return {
        "properties": {
            "fragment_id": {"type": "keyword"},
            "document_id": {"type": "keyword"},
            "section_id": {"type": "keyword"},
            "path": {"type": "keyword"},
            "start_line": {"type": "integer"},
            "end_line": {"type": "integer"},
            "text": _TEXT,
            "position": {"type": "integer"},
            "content_hash": {"type": "keyword"},
            "embedding": _vector_field(dim),
        }
    }


@beartype
def bootstrap_indexes(settings: NavSettings | None = None) -> tuple[str, str, str]:
    """Create the L0/L1/L2 indexes if they do not exist yet. Return the index names.

    Creation goes through `anlp_core.es.ensure_index` (idempotent: an existing index is
    left untouched). Calling it again is safe.
    """
    cfg = settings if settings is not None else nav_settings()
    ensure_index(cfg.index_l0, l0_mapping(), cfg.base)
    ensure_index(cfg.index_l1, l1_mapping(cfg.embedding_dim), cfg.base)
    ensure_index(cfg.index_l2, l2_mapping(cfg.embedding_dim), cfg.base)
    return cfg.indexes


if __name__ == "__main__":
    print(f"Indexes created: {bootstrap_indexes()}")
