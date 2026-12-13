"""Elasticsearch: client and index setup (shared infrastructure).

Only the generic part lives here: the client and idempotent creation of an index
from a supplied mapping. The mappings of specific indices (`anlp_excerpts`, L0/L1/L2)
stay in the labs, because they are the labs' data contracts.
"""

from __future__ import annotations

from typing import Any

from beartype import beartype
from elasticsearch import Elasticsearch

from anlp_core.config import Settings, get_settings


@beartype
def es_client(settings: Settings | None = None) -> Elasticsearch:
    """Elasticsearch client built from the environment settings."""
    cfg = settings if settings is not None else get_settings()
    return Elasticsearch(cfg.es_url)


@beartype
def ensure_index(
    index: str,
    mapping: dict[str, Any],
    settings: Settings | None = None,
) -> str:
    """Create the index if it does not exist yet (idempotent). Return the index name."""
    cfg = settings if settings is not None else get_settings()
    client = es_client(cfg)
    if not client.indices.exists(index=index):
        client.indices.create(index=index, mappings=mapping)
    return index
