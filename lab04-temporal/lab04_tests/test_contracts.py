"""M0: контракты Workflow — sandbox-safe (без langchain/ES) и стабильные ключи."""

from __future__ import annotations

import subprocess
import sys

from anlp_temporal.contracts import (
    IngestRequest,
    IngestSummary,
    ReportRef,
    ingest_batch_key,
    report_period_key,
)


def test_contracts_are_sandbox_safe() -> None:
    """`contracts` не тянет langchain/elasticsearch/anlp_* (иначе sandbox сломается).

    Проверяем в **чистом подпроцессе**: в общем процессе pytest другие тесты уже
    могли импортировать `anlp_*`, поэтому `sys.modules` основного процесса не годится.
    """
    code = (
        "import sys, anlp_temporal.contracts as c;"
        "forbidden = ('langchain', 'langchain_core', 'elasticsearch', 'anlp_agent', 'anlp_nav', 'anlp_harness');"
        "loaded = [n for n in forbidden if any(m == n or m.startswith(n + '.') for m in sys.modules)];"
        "print(','.join(loaded))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "", result.stdout


def test_ingest_request_and_summary_roundtrip() -> None:
    """`IngestRequest`/`IngestSummary` сериализуются как JSON (границы payload)."""
    request = IngestRequest(folder="input", batch_id="abc123")
    assert request.model_dump() == {"folder": "input", "batch_id": "abc123"}
    summary = IngestSummary(documents=2, fragments=9, batch_id="abc123")
    assert summary.status == "completed"
    assert IngestSummary.model_validate(summary.model_dump()) == summary


def test_report_ref_defaults() -> None:
    """`ReportRef` по умолчанию `completed` и не несёт текст отчёта."""
    ref = ReportRef(
        report_id="deadbeef",
        path="_reports/topics_2026-12-13.md",
        period="2026-12-13",
        documents_covered=3,
        documents_total=3,
    )
    assert ref.status == "completed"
    assert "text" not in ref.model_dump()


def test_durable_keys_format() -> None:
    """Durable-ключи имеют форму `ingest:<batch_id>` / `report:<period>`."""
    assert ingest_batch_key("abc") == "ingest:abc"
    assert report_period_key("2026-12-13") == "report:2026-12-13"
