"""The Lab 03 Elasticsearch search backend.

The same `SearchBackend` contract as `MemoryBackend`, but over real L0/L1/L2 indexes:

- **full-text** — `multi_match`/`match` ranked by BM25;
- **grep** — a literal substring: fetch `match_phrase` candidates on the text field and
  **confirm the substring in code** (a ranked result must not be passed off as grep);
- **vector** — `knn` over the `embedding` field (`dense_vector`, cosine);
- pagination — `from`/`size`; for `complete=True` everything is read (a `search_after`
  style via successive pages), without top-k.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from beartype import beartype
from elasticsearch import Elasticsearch

from anlp_nav.config import NavSettings, nav_settings
from anlp_nav.index import EmbeddingFn
from anlp_nav.schemas import CorpusDocument, DocSummary, Fragment
from anlp_nav.search_tools import (
    MAX_COMPLETE_HITS,
    SNIPPET_CHARS,
    Level,
    SearchHit,
    SearchResultPage,
)


@beartype
def _as_dict(response: object) -> dict[str, Any]:
    """Coerce an ES response (`ObjectApiResponse`/dict) into a plain dict.

    `ObjectApiResponse` from `elastic_transport` is neither a `dict` nor a `Mapping`,
    but supports `dict(...)`. So we check for `keys` and copy.
    """
    if isinstance(response, Mapping):
        return dict(cast(Mapping[str, Any], response))
    if hasattr(response, "keys"):
        return dict(cast(Any, response))
    raise TypeError(f"Unexpected Elasticsearch response: {type(response)!r}")


@beartype
def _doc_field(hit: dict[str, Any], name: str, default: Any = None) -> Any:
    """Read a field from the `_source` of an ES hit."""
    source = hit.get("_source", {})
    if isinstance(source, dict):
        return cast(dict[str, Any], source).get(name, default)
    return default


@beartype
def _total_value(response: dict[str, Any], fallback: int) -> int:
    """Read `hits.total.value` from an ES response (or the fallback)."""
    hits_obj = response.get("hits")
    if not isinstance(hits_obj, dict):
        return fallback
    total_obj = cast(dict[str, Any], hits_obj).get("total")
    if isinstance(total_obj, dict):
        value = cast(dict[str, Any], total_obj).get("value")
        if isinstance(value, int):
            return value
    return fallback


@beartype
def _raw_hits(response: dict[str, Any]) -> list[dict[str, Any]]:
    """The `hits.hits` list from an ES response."""
    hits_obj = response.get("hits")
    if not isinstance(hits_obj, dict):
        return []
    raw = cast(dict[str, Any], hits_obj).get("hits")
    if not isinstance(raw, list):
        return []
    result: list[dict[str, Any]] = []
    for item in cast(list[object], raw):
        if isinstance(item, dict):
            result.append(cast(dict[str, Any], item))
    return result


class ElasticBackend:
    """Search over the L0/L1/L2 indexes in Elasticsearch."""

    def __init__(
        self,
        settings: NavSettings,
        client: Elasticsearch,
        embed_fn: EmbeddingFn | None = None,
    ) -> None:
        self._settings = settings
        self._client = client
        self._embed_fn = embed_fn

    @property
    def supports_vector(self) -> bool:
        """Whether vector search is available (requires an embedding function)."""
        return self._embed_fn is not None

    def _index(self, level: Level) -> str:
        """The index name of a level."""
        return self._settings.index_l1 if level == "l1" else self._settings.index_l2

    def _l2_hit(self, source: dict[str, Any], score: float) -> SearchHit:
        """Build a `SearchHit` from an L2 `_source`."""
        return SearchHit(
            level="l2",
            hit_id=str(source.get("fragment_id", "")),
            document_id=str(source.get("document_id", "")),
            score=score,
            snippet=str(source.get("text", ""))[:SNIPPET_CHARS],
            path=str(source.get("path", "")),
            start_line=int(source.get("start_line", 0)),
            end_line=int(source.get("end_line", 0)),
            section_id=str(source.get("section_id", "")),
            position=int(source.get("position", 0)),
        )

    def _l1_hit(self, source: dict[str, Any], score: float) -> SearchHit:
        """Build a `SearchHit` from an L1 `_source`."""
        return SearchHit(
            level="l1",
            hit_id=str(source.get("document_id", "")),
            document_id=str(source.get("document_id", "")),
            score=score,
            snippet=str(source.get("summary", ""))[:SNIPPET_CHARS],
            path=str(source.get("path", "")),
            start_line=1,
            end_line=1,
            section_id="",
            position=0,
        )

    def _parse_page(
        self, response: dict[str, Any], *, level: Level, page: int, page_size: int, mode: str
    ) -> SearchResultPage:
        """Turn an ES response into a `SearchResultPage`."""
        raw_hits = _raw_hits(response)
        total = _total_value(response, len(raw_hits))
        hits: list[SearchHit] = []
        for hit in raw_hits:
            source = cast(dict[str, Any], hit.get("_source", {}))
            score = float(hit.get("_score") or 0.0)
            hits.append(self._l1_hit(source, score) if level == "l1" else self._l2_hit(source, score))
        next_cursor = str(page + 1) if page * page_size < total else None
        return SearchResultPage(
            hits=hits, total=total, page=page, page_size=page_size,
            next_cursor=next_cursor, complete=False, mode=mode,
        )

    def _search(
        self, level: Level, query: dict[str, Any], *, page: int, page_size: int,
        mode: str, knn: dict[str, Any] | None = None,
    ) -> SearchResultPage:
        """A single ES query with from/size pagination."""
        body: dict[str, Any] = {
            "query": query,
            "from": max(0, (page - 1) * page_size),
            "size": page_size,
        }
        if knn is not None:
            body["knn"] = knn
            body.pop("query", None)
        response = _as_dict(self._client.search(index=self._index(level), body=body))
        return self._parse_page(response, level=level, page=page, page_size=page_size, mode=mode)

    def _search_complete(
        self, level: Level, query: dict[str, Any], *, mode: str, knn: dict[str, Any] | None = None
    ) -> SearchResultPage:
        """The full output without top-k: read page by page until exhausted."""
        page_size = 500
        page = 1
        all_hits: list[SearchHit] = []
        total = 0
        while page * page_size <= MAX_COMPLETE_HITS:
            result = self._search(
                level, query, page=page, page_size=page_size, mode=mode, knn=knn
            )
            all_hits.extend(result.hits)
            total = result.total
            if page * page_size >= total or not result.hits:
                break
            page += 1
        return SearchResultPage(
            hits=all_hits, total=total, page=1, page_size=len(all_hits) or page_size,
            next_cursor=None, complete=True, mode=mode,
        )

    def _text_query(self, field: str, query: str) -> dict[str, Any]:
        """A ranked full-text query on a field."""
        return {"match": {field: {"query": query}}}

    def full_text(
        self, level: Level, query: str, *, scope: str | None, page: int,
        page_size: int, complete: bool, cursor: str | None,
    ) -> SearchResultPage:
        """Ranked (BM25) search on the level's text field."""
        field = "summary" if level == "l1" else "text"
        body = self._with_scope(self._text_query(field, query), scope, level)
        if complete:
            return self._search_complete(level, body, mode="full-text")
        return self._search(level, body, page=page, page_size=page_size, mode="full-text")

    def grep(
        self, level: Level, substring: str, *, scope: str | None, page: int,
        page_size: int, complete: bool, cursor: str | None,
    ) -> SearchResultPage:
        """Literal search: `match_phrase` candidates + substring confirmation in code.

        A ranked result must not be passed off as grep, so after ES pre-selection we
        check the substring in the fragment text and drop the unconfirmed candidates.
        """
        field = "summary" if level == "l1" else "text"
        candidates = self._search_complete(
            level,
            self._with_scope({"match_phrase": {field: substring}}, scope, level),
            mode="grep",
        )
        needle = substring.lower()
        verified = [hit for hit in candidates.hits if needle in hit.snippet.lower()]
        if complete:
            return SearchResultPage(
                hits=verified, total=len(verified), page=1, page_size=len(verified) or page_size,
                next_cursor=None, complete=True, mode="grep",
            )
        start = max(0, (page - 1) * page_size)
        window = verified[start : start + page_size]
        next_cursor = str(start + page_size) if start + page_size < len(verified) else None
        return SearchResultPage(
            hits=window, total=len(verified), page=page, page_size=page_size,
            next_cursor=next_cursor, complete=False, mode="grep",
        )

    def vector(
        self, level: Level, query: str, *, scope: str | None, page: int,
        page_size: int, complete: bool, cursor: str | None,
    ) -> SearchResultPage:
        """kNN over the `embedding` field."""
        if self._embed_fn is None:
            raise ValueError("Vector search unavailable: no embedding function is set")
        vector = list(self._embed_fn([query])[0])
        knn: dict[str, Any] = {
            "field": "embedding",
            "query_vector": vector,
            "k": page_size if not complete else MAX_COMPLETE_HITS,
            "num_candidates": max(50, page_size * 10),
        }
        scope_query = self._scope_only(scope)
        if scope_query is not None:
            knn["filter"] = scope_query
        if complete:
            return self._search_complete(level, {"match_all": {}}, mode="vector", knn=knn)
        return self._search(level, {"match_all": {}}, page=page, page_size=page_size, mode="vector", knn=knn)

    def _scope_only(self, scope: str | None) -> dict[str, Any] | None:
        """A scope filter (on `path`) for knn, or `None`."""
        if scope is None or scope in ("", "*", "."):
            return None
        return {"prefix": {"path": scope.rstrip("/") + "/"}}

    def _with_scope(self, query: dict[str, Any], scope: str | None, level: Level) -> dict[str, Any]:
        """Wrap a query in a scope filter (on `path`)."""
        scope_query = self._scope_only(scope)
        if scope_query is None:
            return query
        return {"bool": {"must": [query], "filter": [scope_query]}}

    def list_l0(
        self, *, page: int, page_size: int, complete: bool, cursor: str | None,
    ) -> tuple[list[CorpusDocument], int, str | None]:
        """The L0 listing from the catalog index."""
        body: dict[str, Any] = {
            "query": {"match_all": {}},
            "sort": [{"path": {"order": "asc"}}],
            "from": 0 if complete else max(0, (page - 1) * page_size),
            "size": MAX_COMPLETE_HITS if complete else page_size,
        }
        response = _as_dict(self._client.search(index=self._settings.index_l0, body=body))
        raw_hits = _raw_hits(response)
        total = _total_value(response, len(raw_hits))
        documents = [CorpusDocument.model_validate(hit.get("_source", {})) for hit in raw_hits]
        if complete:
            return documents, total, None
        next_cursor = str(page + 1) if page * page_size < total else None
        return documents, total, next_cursor

    def get_l1(self, document_id: str) -> DocSummary | None:
        """The document's L1 summary by ID."""
        if not self._client.exists(index=self._settings.index_l1, id=document_id):
            return None
        response = _as_dict(self._client.get(index=self._settings.index_l1, id=document_id))
        return DocSummary.model_validate(response.get("_source", {}))

    def get_fragment(self, fragment_id: str) -> Fragment | None:
        """An L2 fragment by ID."""
        if not self._client.exists(index=self._settings.index_l2, id=fragment_id):
            return None
        response = _as_dict(self._client.get(index=self._settings.index_l2, id=fragment_id))
        return Fragment.model_validate(response.get("_source", {}))

    def fragments_of_document(self, document_id: str) -> list[Fragment]:
        """All L2 fragments of a document, ordered by position."""
        body: dict[str, Any] = {
            "query": {"term": {"document_id": document_id}},
            "sort": [{"position": {"order": "asc"}}],
            "size": MAX_COMPLETE_HITS,
        }
        response = _as_dict(self._client.search(index=self._settings.index_l2, body=body))
        raw_hits = _raw_hits(response)
        return [Fragment.model_validate(hit.get("_source", {})) for hit in raw_hits]

    def neighbors(self, fragment_id: str, radius: int) -> list[Fragment]:
        """Neighboring fragments (+/- radius) inside the document."""
        fragment = self.get_fragment(fragment_id)
        if fragment is None:
            return []
        fragments = self.fragments_of_document(fragment.document_id)
        index = next(
            (i for i, item in enumerate(fragments) if item.fragment_id == fragment_id), -1
        )
        if index < 0:
            return []
        return fragments[max(0, index - radius) : index + radius + 1]


@beartype
def elastic_backend(
    settings: NavSettings | None = None,
    client: Elasticsearch | None = None,
    embed_fn: EmbeddingFn | None = None,
    *,
    allow_vector: bool = True,
) -> ElasticBackend:
    """Build the ES search backend.

    By default it wires the OpenRouter embedding function (the same model as at
    ingestion); otherwise `vector` search would fail with "no embedding function is set".
    `allow_vector=False` selects a deterministic, network-free mode (no embeddings).
    """
    cfg = settings if settings is not None else nav_settings()
    from anlp_core.es import es_client

    es = client if client is not None else es_client(cfg.base)
    if embed_fn is None and allow_vector:
        from anlp_nav.index import openrouter_embeddings

        embed_fn = openrouter_embeddings(cfg)
    return ElasticBackend(cfg, es, embed_fn)


__all__ = ["ElasticBackend", "elastic_backend"]
