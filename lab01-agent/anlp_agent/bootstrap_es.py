"""Bootstrap индекса Elasticsearch для выдержек Lab 01.

Тонкая обёртка над общей инфраструктурой (`anlp_core.es`): здесь остаётся только
lab-специфичный mapping индекса выдержек. Создаётся клиентом напрямую (не через
MCP) — это разовая подготовка инфраструктуры; сами операции записи/поиска в лабе
идут через MCP.
"""

from __future__ import annotations

from typing import Any

from beartype import beartype

from anlp_core.config import Settings, get_settings
from anlp_core.config import Settings, get_settings
from anlp_core.es import ensure_index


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
def ensure_excerpts_index(settings: Settings | None = None) -> str:
    """Создать индекс выдержек, если его ещё нет. Вернуть имя индекса."""
    cfg = settings if settings is not None else get_settings()
    return ensure_index(cfg.es_index_excerpts, excerpts_mapping(), cfg)


if __name__ == "__main__":
    name = ensure_excerpts_index()
    print(f"Индекс выдержек готов: {name}")
