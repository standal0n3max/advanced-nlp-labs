"""M3: mapping индекса отчётов `anlp_l0_reports` и идемпотентный bootstrap."""

from __future__ import annotations

from typing import Any

import pytest

from anlp_core import es as core_es
from anlp_core.config import Settings
from anlp_temporal.bootstrap_es import bootstrap_reports, reports_mapping
from anlp_temporal.config import TemporalSettings


class FakeIndices:
    """Заглушка `client.indices` (exists/create) с учётом созданных индексов."""

    def __init__(self, existing: set[str] | None = None) -> None:
        self.created: list[str] = []
        self._existing = set(existing or set())

    def exists(self, *, index: str) -> bool:
        return index in self._existing

    def create(self, *, index: str, mappings: dict[str, Any]) -> None:
        del mappings
        self.created.append(index)
        self._existing.add(index)


class FakeES:
    """Мини-заглушка ES-клиента для `ensure_index`."""

    def __init__(self, existing: set[str] | None = None) -> None:
        self.indices = FakeIndices(existing)


def test_reports_mapping_has_expected_fields() -> None:
    """Mapping содержит метаданные отчёта: id/period/path/title/status/corpus_hash."""
    properties = reports_mapping()["properties"]
    assert set(properties) == {
        "report_id",
        "period",
        "path",
        "title",
        "created_at",
        "documents_covered",
        "documents_total",
        "status",
        "corpus_hash",
    }
    assert properties["report_id"] == {"type": "keyword"}
    assert properties["documents_covered"] == {"type": "integer"}
    # Векторов в индексе отчётов нет — отчёт открывается по report_id, не векторным поиском.
    assert "embedding" not in properties


def test_bootstrap_creates_index_once(
    temporal_settings_fixture: TemporalSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`bootstrap_reports` создаёт индекс `anlp_l0_reports`, если его ещё нет."""
    fake = FakeES()

    def fake_es_client(settings: Settings | None = None) -> FakeES:
        del settings
        return fake

    monkeypatch.setattr(core_es, "es_client", fake_es_client)
    name = bootstrap_reports(temporal_settings_fixture)
    assert name == temporal_settings_fixture.index_reports
    assert fake.indices.created == [temporal_settings_fixture.index_reports]


def test_bootstrap_is_idempotent(
    temporal_settings_fixture: TemporalSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Повторный bootstrap не пересоздаёт существующий индекс (ensure_index)."""
    fake = FakeES(existing={temporal_settings_fixture.index_reports})

    def fake_es_client(settings: Settings | None = None) -> FakeES:
        del settings
        return fake

    monkeypatch.setattr(core_es, "es_client", fake_es_client)
    bootstrap_reports(temporal_settings_fixture)
    assert fake.indices.created == []
