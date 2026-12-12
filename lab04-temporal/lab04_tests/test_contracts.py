"""M0–M3: контракты Workflow — sandbox-safe (без langchain/ES) и стабильные ключи."""

from __future__ import annotations

import subprocess
import sys

import pytest
from pydantic import ValidationError

from anlp_temporal.contracts import (
    ANALYZE_ACTIVITY_NAME,
    FREEZE_SCOPE_ACTIVITY_NAME,
    INGEST_ACTIVITY_NAME,
    PUBLISH_REPORT_ACTIVITY_NAME,
    ActivityPolicy,
    AnalyzeRequest,
    IngestRequest,
    IngestSummary,
    ReportDraft,
    ReportRef,
    ReportRequest,
    ReportScope,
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
    assert request.folder == "input"
    assert request.batch_id == "abc123"
    assert request.policy.maximum_attempts == 3
    assert request.policy.start_to_close_seconds == 900.0
    dumped = request.model_dump()
    assert set(dumped) == {"folder", "batch_id", "policy"}
    assert IngestRequest.model_validate(dumped) == request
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


def test_activity_name_and_policy_bounds() -> None:
    """Имя Activity стабильно, а политика валидирует границы (попытки/таймауты > 0)."""
    assert INGEST_ACTIVITY_NAME == "ingest_activity"
    with pytest.raises(ValidationError):
        ActivityPolicy(maximum_attempts=0)
    with pytest.raises(ValidationError):
        ActivityPolicy(heartbeat_seconds=0)
    policy = ActivityPolicy(maximum_attempts=5, heartbeat_seconds=10, start_to_close_seconds=120)
    assert policy.maximum_attempts == 5


def test_report_activity_names_stable() -> None:
    """Имена Activity отчёта стабильны (Workflow вызывает их по строке)."""
    assert FREEZE_SCOPE_ACTIVITY_NAME == "freeze_scope"
    assert ANALYZE_ACTIVITY_NAME == "analyze_activity"
    assert PUBLISH_REPORT_ACTIVITY_NAME == "publish_report"


def test_report_scope_roundtrip() -> None:
    """`ReportScope` сериализуется как JSON (границы payload — только ID и хэш)."""
    scope = ReportScope(document_ids=("a", "b"), corpus_hash="deadbeef")
    assert scope.document_ids == ("a", "b")
    dumped = scope.model_dump()
    assert set(dumped) == {"document_ids", "corpus_hash"}
    assert ReportScope.model_validate(dumped) == scope


def test_analyze_request_and_draft_roundtrip() -> None:
    """`AnalyzeRequest`/`ReportDraft` ходят как pydantic-модели, текст — в файле."""
    request = AnalyzeRequest(
        period="2026-12-13T02:00",
        scope=ReportScope(document_ids=(), corpus_hash="h"),
    )
    assert AnalyzeRequest.model_validate(request.model_dump()) == request
    draft = ReportDraft(
        report_id="deadbeef",
        period="2026-12-13T02:00",
        title="Темы",
        draft_path="_reports/draft_2026-12-13T02:00.md",
        corpus_hash="h",
        documents_covered=1,
        documents_total=2,
        status="partial",
    )
    assert draft.status == "partial"
    # В history уходит только путь к черновику, не сам текст.
    assert "text" not in draft.model_dump()
    assert ReportDraft.model_validate(draft.model_dump()) == draft


def test_report_request_defaults() -> None:
    """`ReportRequest` по умолчанию с пустым периодом и политикой Activity."""
    request = ReportRequest()
    assert request.period == ""
    assert request.policy.maximum_attempts == 3
    assert set(request.model_dump()) == {"period", "policy"}
