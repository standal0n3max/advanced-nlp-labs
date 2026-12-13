"""The ElasticBackend: ES query building and response parsing on a fake client.

Unit tests need no live Elasticsearch: the fake client stores records and offers a minimal
search (substring/term) that is enough to check that the backend builds correct queries and
parses responses.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from elasticsearch import Elasticsearch

from anlp_core.config import Settings
from anlp_nav.config import CORPUS_ID, NavSettings, nav_settings
from anlp_nav.es_backend import ElasticBackend
from anlp_nav.index import index_levels
from anlp_nav.levels import build_corpus_levels

from . import seed_corpus


class FakeIndices:
    """A stub for `indices` (refresh)."""

    def __init__(self) -> None:
        self.refreshed: list[str] = []

    def refresh(self, index: str) -> None:
        self.refreshed.append(index)


class FakeSearchClient:
    """A fake ES: stores `_source` and offers a minimal search/get."""

    def __init__(self) -> None:
        self.docs: dict[tuple[str, str], dict[str, Any]] = {}
        self.indices = FakeIndices()
        self.last_body: dict[str, Any] = {}

    def index(self, *, index: str, id: str, document: dict[str, Any]) -> None:
        self.docs[(index, id)] = document

    def exists(self, *, index: str, id: str) -> bool:
        return (index, id) in self.docs

    def get(self, *, index: str, id: str) -> dict[str, Any]:
        return {"_source": self.docs[(index, id)]}

    def search(self, *, index: str, body: dict[str, Any]) -> dict[str, Any]:
        self.last_body = body
        sources = [src for (idx, _id), src in self.docs.items() if idx == index]
        query = body.get("query", {})
        matched = [src for src in sources if self._matches(src, query)]
        # Sort by path/position if requested.
        for sort in body.get("sort", []):
            for field in sort:
                matched.sort(key=lambda src: str(src.get(field, "")))
        start = int(body.get("from", 0))
        size = int(body.get("size", len(matched)))
        window = matched[start : start + size]
        return {
            "hits": {
                "total": {"value": len(matched)},
                "hits": [{"_source": src, "_score": 1.0} for src in window],
            }
        }

    @staticmethod
    def _matches(source: dict[str, Any], query: dict[str, Any]) -> bool:
        """A minimal matcher: match_all / term / match / match_phrase / bool."""
        if not query or "match_all" in query:
            return True
        if "term" in query:
            field, value = next(iter(query["term"].items()))
            return str(source.get(field, "")).lower() == str(value).lower()
        if "match_phrase" in query:
            field, value = next(iter(query["match_phrase"].items()))
            return str(value).lower() in str(source.get(field, "")).lower()
        if "match" in query:
            match_spec = cast(dict[str, Any], query["match"])
            field, spec = next(iter(match_spec.items()))
            match_value: object = cast(dict[str, Any], spec)["query"] if isinstance(spec, dict) else spec
            return str(match_value).lower() in str(source.get(field, "")).lower()
        if "bool" in query:
            must = query["bool"].get("must", [])
            return all(FakeSearchClient._matches(source, item) for item in must)
        return True


def _setup(tmp_path: Path) -> tuple[ElasticBackend, NavSettings, FakeSearchClient]:
    """Build the corpus, write it to the fake ES, and return the ES backend."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    levels = build_corpus_levels(data_dir, CORPUS_ID)
    settings = nav_settings(base=Settings(ANLP_LAB_ROOT=tmp_path))
    fake = FakeSearchClient()
    index_levels(levels, settings, client=cast(Any, fake), with_embeddings=False)
    backend = ElasticBackend(settings, cast(Elasticsearch, fake))
    return backend, settings, fake


def test_full_text_query_targets_level_field(tmp_path: Path) -> None:
    """Full-text builds a `match` on the level field (summary for L1, text for L2)."""
    backend, _settings, fake = _setup(tmp_path)
    backend.full_text("l1", "search", scope=None, page=1, page_size=5, complete=False, cursor=None)
    assert "match" in fake.last_body["query"]
    assert "summary" in fake.last_body["query"]["match"]
    backend.full_text("l2", "search", scope=None, page=1, page_size=5, complete=False, cursor=None)
    assert "text" in fake.last_body["query"]["match"]


def test_grep_confirms_substring(tmp_path: Path) -> None:
    """grep uses match_phrase and confirms the substring in code."""
    backend, _settings, _fake = _setup(tmp_path)
    page = backend.grep(
        "l2", "FACT-CONTROL", scope=None, page=1, page_size=100, complete=True, cursor=None
    )
    assert page.total >= 1
    assert all("fact-control" in hit.snippet.lower() for hit in page.hits)


def test_scope_builds_bool_filter(tmp_path: Path) -> None:
    """scope wraps the query in a bool with a prefix filter on path."""
    backend, _settings, fake = _setup(tmp_path)
    backend.full_text("l2", "search", scope="storage", page=1, page_size=5, complete=False, cursor=None)
    query = fake.last_body["query"]
    assert "bool" in query
    assert query["bool"]["filter"][0]["prefix"]["path"].startswith("storage")


def test_l0_list_and_navigation(tmp_path: Path) -> None:
    """The L0 listing, getting L1, and reading an L2 fragment with neighbors."""
    backend, _settings, _fake = _setup(tmp_path)
    documents, total, _cursor = backend.list_l0(page=1, page_size=5, complete=False, cursor=None)
    assert total >= 40
    assert len(documents) == 5
    document_id = documents[0].document_id
    summary = backend.get_l1(document_id)
    assert summary is not None
    fragments = backend.fragments_of_document(document_id)
    assert fragments
    neighbors = backend.neighbors(fragments[0].fragment_id, 1)
    assert neighbors


def test_backend_supports_vector_with_embed_fn(tmp_path: Path) -> None:
    """`elastic_backend` with an embedding function enables vector search."""
    from anlp_nav.es_backend import elastic_backend

    settings = nav_settings(base=Settings(ANLP_LAB_ROOT=tmp_path))
    client = Elasticsearch("http://localhost:9200")  # the constructor does not connect
    backend = elastic_backend(settings, client=client, embed_fn=lambda texts: [[0.0] for _ in texts])
    assert backend.supports_vector is True


def test_backend_disables_vector_without_embed_fn(tmp_path: Path) -> None:
    """`allow_vector=False` keeps vector search off (no network)."""
    from anlp_nav.es_backend import elastic_backend

    settings = nav_settings(base=Settings(ANLP_LAB_ROOT=tmp_path))
    client = Elasticsearch("http://localhost:9200")
    backend = elastic_backend(settings, client=client, allow_vector=False)
    assert backend.supports_vector is False
