"""Bootstrap the Elasticsearch index for Lab 01 excerpts.

A thin wrapper over the shared infrastructure (`anlp_core.es`): only the
lab-specific excerpt index mapping lives here. It is created directly by the client
(not through MCP) — a one-time infrastructure setup; the lab's own write/search
operations go through MCP.
"""

from __future__ import annotations

from typing import Any

from beartype import beartype

from anlp_core.config import Settings, get_settings
from anlp_core.config import Settings, get_settings
from anlp_core.es import ensure_index


@beartype
def excerpts_mapping() -> dict[str, Any]:
    """Mapping of the excerpt index (the Lab 01 -> Lab 03 contract)."""
    return {
        "properties": {
            "excerpt_id": {"type": "keyword"},
            "document_id": {"type": "keyword"},
            "current_path": {"type": "keyword"},
            "title": {"type": "text", "fields": {"keyword": {"type": "keyword"}}},
            "category": {"type": "keyword"},
            "text": {"type": "text"},
            "start_line": {"type": "integer"},
            "end_line": {"type": "integer"},
            "content_hash": {"type": "keyword"},
            "indexed_at": {"type": "date"},
        }
    }


@beartype
def ensure_excerpts_index(settings: Settings | None = None) -> str:
    """Create the excerpt index if it does not exist yet. Return the index name."""
    cfg = settings if settings is not None else get_settings()
    return ensure_index(cfg.es_index_excerpts, excerpts_mapping(), cfg)


if __name__ == "__main__":
    name = ensure_excerpts_index()
    print(f"Excerpt index ready: {name}")
