"""Bootstrap индекса Elasticsearch для выдержек Lab 01.

Создаёт индекс с явным mapping. Идемпотентно: повторный запуск не меняет существующий
индекс. Используется клиентом напрямую (не через MCP) — это разовая подготовка
инфраструктуры; сами операции записи/поиска в лабе идут через MCP.
"""

from __future__ import annotations

from typing import Any

from beartype import beartype
from elasticsearch import Elasticsearch

from anlp_core.config import Settings, get_settings


@beartype
def excerpts_mapping() -> dict[str, Any]:
    """Mapping индекса выдержек (контракт Lab 01 → Lab 03)."""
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
def es_client(settings: Settings | None = None) -> Elasticsearch:
    """Клиент Elasticsearch по настройкам окружения."""
    cfg = settings if settings is not None else get_settings()
    return Elasticsearch(cfg.es_url)


@beartype
def ensure_index(settings: Settings | None = None) -> str:
    """Создать индекс выдержек, если его ещё нет. Вернуть имя индекса."""
    cfg = settings if settings is not None else get_settings()
    client = es_client(cfg)
    if not client.indices.exists(index=cfg.es_index_excerpts):
        client.indices.create(index=cfg.es_index_excerpts, mappings=excerpts_mapping())
    return cfg.es_index_excerpts


if __name__ == "__main__":
    name = ensure_index()
    print(f"Индекс выдержек готов: {name}")
