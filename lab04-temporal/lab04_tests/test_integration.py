"""Integration of the Activity with real Lab 03 ingestion (fake ES, no LLM/MCP).

The heavy parts are replaced pointwise: ES with a mini-stub, embeddings with a deterministic
function, the organizer agent with a `run_turn` stub. The control flow of `run_ingestion` →
`ingest_folder` → L0/L1/L2 construction → writes by stable `_id` is real. We check the
end-to-end path: files from `input` reach the corpus, are indexed idempotently, the catalog
gets a status, and the durable key is set after success.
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
    """A `client.indices` stub (refresh)."""

    def __init__(self) -> None:
        self.refreshed: list[str] = []

    def refresh(self, index: str) -> None:
        self.refreshed.append(index)


class FakeES:
    """A mini ES stub: stores records by `(index, _id)` (idempotent overwrite)."""

    def __init__(self) -> None:
        self.docs: dict[tuple[str, str], dict[str, Any]] = {}
        self.indices = FakeIndices()

    def index(self, *, index: str, id: str, document: dict[str, Any]) -> None:
        self.docs[(index, id)] = document


class StubHarness:
    """A stub ingestion-agent harness: does nothing, the files are already in place."""

    async def run_turn(self, prompt: str, *, thread_id: str) -> None:
        del prompt, thread_id


@pytest.fixture
def fake_es(monkeypatch: pytest.MonkeyPatch) -> FakeES:
    """Replace the Lab 03 ES and embeddings so the ingest runs without the network."""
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
    """Replace the Lab 03 ingestion-agent assembly with a stub (no MCP/LLM)."""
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
    """End-to-end: `input` files → corpus → L0/L1/L2 in ES → status → durable key."""
    write_input(lab_root, "alpha.md", "# Alpha\n\nFirst document about storage.\n")
    write_input(lab_root, "beta.md", "# Beta\n\nSecond document about networks.\n")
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
    """Re-ingesting the same corpus creates no extra records (stable `_id`)."""
    write_input(lab_root, "alpha.md", "# Alpha\n\ntext.\n")
    first = await run_ingest(temporal_settings_fixture, "input", "batch-idem")
    count_after_first = len(fake_es.docs)
    second = await run_ingest(temporal_settings_fixture, "input", "batch-idem")
    assert second.documents == first.documents
    assert len(fake_es.docs) == count_after_first
