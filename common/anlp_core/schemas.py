"""Схемы данных Lab 01: каталог документов и выдержки Elasticsearch.

Эти контракты — фундамент для Lab 03: от совпадения в Elasticsearch можно перейти
к исходному файлу, его папке и соседним строкам.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

IndexingStatus = Literal["indexed", "pending", "error", "empty"]


class CatalogDocument(BaseModel):
    """Запись сервисного каталога (`workspace/catalog.json`).

    `document_id` — стабильный UUID, не выводится из пути и переживает `move`.
    `content_hash` — хэш содержимого (не имени/пути); при перемещении сохраняется.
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
    """Выдержка — точный фрагмент исходного текста с ссылками на строки.

    `excerpt_id` — стабильный ключ диапазона внутри версии документа:
    повторная индексация тех же строк использует тот же ключ (дедупликация).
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
