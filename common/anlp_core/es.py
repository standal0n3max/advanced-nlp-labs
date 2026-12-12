"""Elasticsearch: клиент и подготовка индексов (общая инфраструктура).

Здесь живёт только generic-часть: клиент и идемпотентное создание индекса по
переданному mapping. Маппинги конкретных индексов (`anlp_excerpts`, L0/L1/L2)
остаются в лабах — это их контракты данных.
"""

from __future__ import annotations

from typing import Any

from beartype import beartype
from elasticsearch import Elasticsearch

from anlp_core.config import Settings, get_settings


@beartype
def es_client(settings: Settings | None = None) -> Elasticsearch:
    """Клиент Elasticsearch по настройкам окружения."""
    cfg = settings if settings is not None else get_settings()
    return Elasticsearch(cfg.es_url)


@beartype
def ensure_index(
    index: str,
    mapping: dict[str, Any],
    settings: Settings | None = None,
) -> str:
    """Создать индекс, если его ещё нет (идемпотентно). Вернуть имя индекса."""
    cfg = settings if settings is not None else get_settings()
    client = es_client(cfg)
    if not client.indices.exists(index=index):
        client.indices.create(index=index, mappings=mapping)
    return index
