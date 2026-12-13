"""The `anlp_l0_reports` report index mapping (via `anlp_core.es.ensure_index`).

Topic reports live **separately** from the L0 corpus (`anlp_l0`): the analysis must not see
them. So reports get their own index with metadata fields (`report_id`, `period`, `path`,
`title`, `created_at`, `documents_covered`, `documents_total`, `status`, `corpus_hash`).
There are no vectors here — a report opens by `report_id` through `_reports/index.json`, not
by vector search.

Creation is idempotent: `ensure_index` leaves an existing index untouched. To recreate from
scratch, delete the index (`curl -X DELETE`) — see the README.
"""

from __future__ import annotations

from typing import Any

from beartype import beartype

from anlp_core.es import ensure_index
from anlp_temporal.config import TemporalSettings, temporal_settings

# The default text-field type (standard analyzer).
_TEXT = {"type": "text"}


@beartype
def reports_mapping() -> dict[str, Any]:
    """The `anlp_l0_reports` mapping: topic-report metadata (no vectors)."""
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
    """Create the `anlp_l0_reports` index if it does not exist. Return its name.

    Idempotent: an existing index is left untouched. A repeat call is safe.
    """
    cfg = settings if settings is not None else temporal_settings()
    return ensure_index(cfg.index_reports, reports_mapping(), cfg.base)


if __name__ == "__main__":
    print(f"Report index created: {bootstrap_reports()}")
