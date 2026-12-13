"""M3 — mapping индекса отчётов `anlp_l0_reports` (через `anlp_core.es.ensure_index`).

Отчёты по темам живут **отдельно** от корпуса L0 (`anlp_l0`): их не должен видеть
анализ (ТЗ Lab 04:509). Поэтому у отчётов свой индекс с полями-метаданными
(`report_id`, `period`, `path`, `title`, `created_at`, `documents_covered`,
`documents_total`, `status`, `corpus_hash`). Векторов здесь нет — отчёт открывается
по `report_id` через `_reports/index.json`, а не векторным поиском.

Создание идемпотентно: `ensure_index` не трогает существующий индекс. Чтобы
пересоздать с нуля, удалите индекс (`curl -X DELETE`) — см. README.
"""

from __future__ import annotations

from typing import Any

from beartype import beartype

from anlp_core.es import ensure_index
from anlp_temporal.config import TemporalSettings, temporal_settings

# Тип text-поля по умолчанию (анализатор стандартный).
_TEXT = {"type": "text"}


@beartype
def reports_mapping() -> dict[str, Any]:
    """Mapping `anlp_l0_reports`: метаданные отчёта по темам (без векторов)."""
    return {
        "properties": {
            "report_id": {"type": "keyword"},
            "period": {"type": "keyword"},
            "path": {"type": "keyword"},
            "title": _TEXT,
            "created_at": {"type": "keyword"},
            "documents_covered": {"type": "integer"},
            "documents_total": {"type": "integer"},
            "status": {"type": "keyword"},
            "corpus_hash": {"type": "keyword"},
        }
    }


@beartype
def bootstrap_reports(settings: TemporalSettings | None = None) -> str:
    """Создать индекс отчётов `anlp_l0_reports`, если его ещё нет. Вернуть имя.

    Идемпотентно: существующий индекс не трогается. Повторный вызов безопасен.
    """
    cfg = settings if settings is not None else temporal_settings()
    return ensure_index(cfg.index_reports, reports_mapping(), cfg.base)


if __name__ == "__main__":
    print(f"Индекс отчётов создан: {bootstrap_reports()}")
