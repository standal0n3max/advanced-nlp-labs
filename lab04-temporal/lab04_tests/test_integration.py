"""M2: интеграция Activity с реальным ingestion Lab 03 (fake ES, без LLM/MCP).

Тяжёлые части подменяются точечно: ES — мини-заглушка, эмбеддинги — детерминированная
функция, агент-организатор — заглушка с `run_turn`. Контроль потока `run_ingestion` →
`ingest_folder` → построение L0/L1/L2 → запись по стабильным `_id` — настоящий.
Проверяем сквозной путь: файлы из `input` попадают в корпус, индексируются
идемпотентно, каталог получает статус, durable-ключ ставится после успеха.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest

from anlp_core.config import Settings
from anlp_nav.config import nav_settings
from anlp_temporal.activities import open_state_store, run_ingest
from anlp_temporal.config import TemporalSettings
from anlp_temporal.contracts import ingest_batch_key
from anlp_temporal.detect import STATE_TASK_ID

from .conftest import write_input


class FakeIndices:
    """Заглушка `client.indices` (refresh)."""

    def __init__(self) -> None:
        self.refreshed: list[str] = []

    def refresh(self, index: str) -> None:
        self.refreshed.append(index)


class FakeES:
    """Мини-заглушка ES: хранит записи по `(index, _id)` (идемпотентная перезапись)."""

    def __init__(self) -> None:
        self.docs: dict[tuple[str, str], dict[str, Any]] = {}
        self.indices = FakeIndices()

    def index(self, *, index: str, id: str, document: dict[str, Any]) -> None:
        self.docs[(index, id)] = document


class StubHarness:
    """Заглушка харнесса ingestion-агента: ничего не делает, файлы уже на месте."""

    async def run_turn(self, prompt: str, *, thread_id: str) -> None:
        del prompt, thread_id


@pytest.fixture
def fake_es(monkeypatch: pytest.MonkeyPatch) -> FakeES:
    """Подменить ES и эмбеддинги Lab 03, чтобы ингест шёл без сети."""
    fake = FakeES()
    import anlp_nav.index as nav_index

    def fake_es_client(settings: Settings | None = None) -> FakeES:
        del settings
        return fake

    def fake_embeddings(nav: Any) -> Any:
        dim = cast(int, nav.embedding_dim)

        def embed(texts: list[str]) -> list[list[float]]:
            return [[0.0] * dim for _ in texts]

        return embed

    monkeypatch.setattr(nav_index, "es_client", fake_es_client)
    monkeypatch.setattr(nav_index, "openrouter_embeddings", fake_embeddings)
    return fake


@pytest.fixture
def stub_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Подменить сборку ingestion-агента Lab 03 заглушкой (без MCP/LLM)."""
    import anlp_nav.ingest as nav_ingest

    async def build_stub(*args: Any, **kwargs: Any) -> StubHarness:
        del args, kwargs
        return StubHarness()

    monkeypatch.setattr(nav_ingest, "build_ingestion_agent", build_stub)


async def test_run_ingest_indexes_real_corpus(
    lab_root: Path,
    settings: Settings,
    temporal_settings_fixture: TemporalSettings,
    fake_es: FakeES,
    stub_agent: None,
) -> None:
    """Сквозной путь: файлы `input` → корпус → L0/L1/L2 в ES → статус → durable-ключ."""
    write_input(lab_root, "alpha.md", "# Alpha\n\nПервый документ про хранение.\n")
    write_input(lab_root, "beta.md", "# Beta\n\nВторой документ про сети.\n")
    outcome = await run_ingest(temporal_settings_fixture, "input", "batch-int")
    assert outcome.status == "completed"
    assert outcome.documents == 2
    assert outcome.fragments >= 2

    data_dir = settings.data_dir
    assert sorted(path.name for path in data_dir.iterdir()) == ["alpha.md", "beta.md"]
    assert list(settings.input_dir.iterdir()) == []

    nav = nav_settings(base=settings)
    l0 = {key for key in fake_es.docs if key[0] == nav.index_l0}
    l1 = {key for key in fake_es.docs if key[0] == nav.index_l1}
    l2 = {key for key in fake_es.docs if key[0] == nav.index_l2}
    assert len(l0) == 2
    assert len(l1) == 2
    assert len(l2) == outcome.fragments

    from anlp_agent.catalog import Catalog

    catalog = Catalog(root_override=settings.workspace_root).load()
    assert len(catalog) == 2
    assert all(doc.indexing_status == "indexed" for doc in catalog.values())

    store = open_state_store(temporal_settings_fixture)
    try:
        assert store.has_operation(STATE_TASK_ID, ingest_batch_key("batch-int"))
    finally:
        store.close()


async def test_run_ingest_is_idempotent(
    lab_root: Path,
    temporal_settings_fixture: TemporalSettings,
    fake_es: FakeES,
    stub_agent: None,
) -> None:
    """Повторный ингест того же корпуса не плодит записи (стабильные `_id`)."""
    write_input(lab_root, "alpha.md", "# Alpha\n\nТекст.\n")
    first = await run_ingest(temporal_settings_fixture, "input", "batch-idem")
    count_after_first = len(fake_es.docs)
    second = await run_ingest(temporal_settings_fixture, "input", "batch-idem")
    assert second.documents == first.documents
    assert len(fake_es.docs) == count_after_first
