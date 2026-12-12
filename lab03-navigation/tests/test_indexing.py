"""M1: mapping индексов L0/L1/L2 и идемпотентная запись через фейковый ES."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest

from anlp_core.config import Settings
from anlp_nav.bootstrap_es import l0_mapping, l1_mapping, l2_mapping
from anlp_nav.config import CORPUS_ID, NavSettings, nav_settings
from anlp_nav.index import SearchIndexClient, index_levels
from anlp_nav.levels import build_corpus_levels

from . import seed_corpus


class FakeIndices:
    """Заглушка `client.indices`: фиксирует refresh-вызовы."""

    def __init__(self) -> None:
        self.refreshed: list[str] = []

    def refresh(self, index: str) -> None:
        self.refreshed.append(index)


class FakeES:
    """Мини-заглушка Elasticsearch: хранит документы по (index, id)."""

    def __init__(self) -> None:
        self.docs: dict[tuple[str, str], dict[str, Any]] = {}
        self.indices = FakeIndices()

    def index(self, *, index: str, id: str, document: dict[str, Any]) -> None:
        self.docs[(index, id)] = document


def _fake() -> tuple[SearchIndexClient, FakeES]:
    fake = FakeES()
    return cast(SearchIndexClient, fake), fake


def _nav_settings(lab_root: Path) -> NavSettings:
    return nav_settings(base=Settings(ANLP_LAB_ROOT=lab_root))


def test_l1_l2_mappings_have_dense_vector() -> None:
    """L1/L2 содержат dense_vector с dims/index/similarity; L0 — без векторов."""
    dim = 1536
    for mapping in (l1_mapping(dim), l2_mapping(dim)):
        embedding = mapping["properties"]["embedding"]
        assert embedding["type"] == "dense_vector"
        assert embedding["dims"] == dim
        assert embedding["index"] is True
        assert embedding["similarity"] == "cosine"
    assert "embedding" not in l0_mapping()["properties"]


def test_l1_mapping_has_nested_structure() -> None:
    """Структура L1 описана как nested с полями секции."""
    structure = l1_mapping(1536)["properties"]["structure"]
    assert structure["type"] == "nested"
    assert {"section_id", "title", "start_line", "end_line"} <= set(structure["properties"])


def test_l2_mapping_has_positions() -> None:
    """L2 содержит позицию, диапазон строк и текст."""
    properties = l2_mapping(1536)["properties"]
    assert {
        "fragment_id",
        "document_id",
        "section_id",
        "start_line",
        "end_line",
        "text",
        "position",
    } <= set(properties)


def test_index_levels_writes_by_stable_id(tmp_path: Path) -> None:
    """Запись идёт по стабильным ID: document_id (L0/L1) и fragment_id (L2)."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    levels = build_corpus_levels(data_dir, CORPUS_ID)
    settings = _nav_settings(tmp_path)
    client, fake = _fake()

    counts = index_levels(levels, settings, client=client, with_embeddings=False, refresh=True)

    assert counts == {"l0": len(levels.l0), "l1": len(levels.l1), "l2": len(levels.l2)}
    for doc in levels.l0:
        assert (settings.index_l0, doc.document_id) in fake.docs
    for summary in levels.l1:
        assert (settings.index_l1, summary.document_id) in fake.docs
    for fragment in levels.l2:
        assert (settings.index_l2, fragment.fragment_id) in fake.docs
    assert fake.indices.refreshed


def test_index_levels_is_idempotent(tmp_path: Path) -> None:
    """Повторная запись не создаёт дублей: число записей не меняется."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    levels = build_corpus_levels(data_dir, CORPUS_ID)
    settings = _nav_settings(tmp_path)
    client, fake = _fake()

    index_levels(levels, settings, client=client, with_embeddings=False)
    first = len(fake.docs)
    index_levels(levels, settings, client=client, with_embeddings=False)
    assert len(fake.docs) == first


def test_index_levels_with_embeddings(tmp_path: Path) -> None:
    """При переданной функции эмбеддингов вектор пишется в L1/L2."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    levels = build_corpus_levels(data_dir, CORPUS_ID)
    settings = _nav_settings(tmp_path)
    client, fake = _fake()

    def embed(texts: list[str]) -> list[list[float]]:
        return [[0.1] * settings.embedding_dim for _ in texts]

    index_levels(levels, settings, client=client, embed_fn=embed)
    for summary in levels.l1:
        stored = cast(list[float], fake.docs[(settings.index_l1, summary.document_id)]["embedding"])
        assert stored == [0.1] * settings.embedding_dim
    for fragment in levels.l2:
        stored = cast(list[float], fake.docs[(settings.index_l2, fragment.fragment_id)]["embedding"])
        assert stored == [0.1] * settings.embedding_dim


def test_index_levels_rejects_wrong_embedding_dim(tmp_path: Path) -> None:
    """Размерность эмбеддинга ≠ LAB03_EMBEDDING_DIM — понятная ошибка до записи в ES."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    levels = build_corpus_levels(data_dir, CORPUS_ID)
    settings = _nav_settings(tmp_path)
    client, _fake_es = _fake()

    def bad_embed(texts: list[str]) -> list[list[float]]:
        return [[0.1, 0.2, 0.3] for _ in texts]

    with pytest.raises(ValueError, match="LAB03_EMBEDDING_DIM"):
        index_levels(levels, settings, client=client, embed_fn=bad_embed)
