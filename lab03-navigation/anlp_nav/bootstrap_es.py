"""Mapping индексов L0/L1/L2 в Elasticsearch (через `anlp_core.es.ensure_index`).

- **L0** (`anlp_l0`) — каталог корпуса: только text/keyword-поля, без векторов.
- **L1** (`anlp_l1`) — сводка и структура документа + `dense_vector` (dims=1536,
  `index=true`, `similarity=cosine`) для векторного поиска по summary/структуре.
- **L2** (`anlp_l2`) — фрагменты текста + `dense_vector` для векторного поиска.

Создание идемпотентно: `ensure_index` не трогает существующий индекс. Чтобы
пересоздать с нуля, удалите индексы (`curl -X DELETE`) — см. README.
"""

from __future__ import annotations

from typing import Any

from beartype import beartype

from anlp_core.es import ensure_index
from anlp_nav.config import NavSettings, nav_settings

# Тип text-поля по умолчанию (анализатор стандартный; для grep используется keyword-поле).
_TEXT = {"type": "text"}


@beartype
def l0_mapping() -> dict[str, Any]:
    """Mapping L0: каталог корпуса (без векторов)."""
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
    """Поле dense_vector для kNN-поиска по косинусу."""
    return {
        "type": "dense_vector",
        "dims": dim,
        "index": True,
        "similarity": "cosine",
    }


@beartype
def l1_mapping(dim: int) -> dict[str, Any]:
    """Mapping L1: summary/структура + эмбеддинг (dense_vector)."""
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
    """Mapping L2: фрагменты текста + эмбеддинг (dense_vector)."""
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
    """Создать индексы L0/L1/L2, если их ещё нет. Вернуть имена индексов.

    Создание идёт через `anlp_core.es.ensure_index` (идемпотентно: существующий
    индекс не трогается). Повторный вызов безопасен.
    """
    cfg = settings if settings is not None else nav_settings()
    ensure_index(cfg.index_l0, l0_mapping(), cfg.base)
    ensure_index(cfg.index_l1, l1_mapping(cfg.embedding_dim), cfg.base)
    ensure_index(cfg.index_l2, l2_mapping(cfg.embedding_dim), cfg.base)
    return cfg.indexes


if __name__ == "__main__":
    print(f"Индексы созданы: {bootstrap_indexes()}")
