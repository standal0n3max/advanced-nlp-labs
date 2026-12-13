"""Write L0/L1/L2 to Elasticsearch, idempotently by stable IDs.

Idempotency comes from making the ES `_id` equal to the level's stable key
(`document_id` for L0/L1, `fragment_id` for L2). Re-ingesting an unchanged document
overwrites the same record instead of creating a duplicate.

Embeddings are computed via `anlp_core.llm.build_embeddings` (OpenRouter,
`openai/text-embedding-3-small`, 1536). An embedding function can be passed explicitly,
which removes the need for the network (tests, deterministic runs). When embeddings are
disabled, the vector fields stay empty while the text/keyword part of the index still works.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol, runtime_checkable

from beartype import beartype

from anlp_core.es import es_client
from anlp_core.llm import build_embeddings
from anlp_nav.config import NavSettings, nav_settings
from anlp_nav.levels import CorpusLevels
from anlp_nav.schemas import CorpusDocument, DocSummary, Fragment

# An embedding function: a list of texts -> a list of vectors.
EmbeddingFn = Callable[[list[str]], list[list[float]]]


class IndexNamespace(Protocol):
    """The `client.indices` namespace (only `refresh` is needed)."""

    def refresh(self, index: str) -> object: ...


@runtime_checkable
class SearchIndexClient(Protocol):
    """The structural contract of an ES client for writing (lets tests substitute it)."""

    indices: IndexNamespace

    def index(self, *, index: str, id: str, document: dict[str, object]) -> object: ...


@beartype
def openrouter_embeddings(settings: NavSettings) -> EmbeddingFn:
    """An embedding function via OpenRouter (the same model as in the other labs)."""
    model = build_embeddings(settings.base)

    def embed(texts: list[str]) -> list[list[float]]:
        return [list(vector) for vector in model.embed_documents(texts)]

    return embed


@beartype
def _document_l0(doc: CorpusDocument) -> dict[str, object]:
    """The L0 record body."""
    return doc.model_dump()


@beartype
def _document_l1(summary: DocSummary, embedding: list[float] | None) -> dict[str, object]:
    """The L1 record body (structure + an optional embedding)."""
    body: dict[str, object] = summary.model_dump(exclude={"embedding"})
    if embedding is not None:
        body["embedding"] = embedding
    return body


@beartype
def _document_l2(fragment: Fragment, embedding: list[float] | None) -> dict[str, object]:
    """The L2 record body (text + position + an optional embedding)."""
    body: dict[str, object] = fragment.model_dump(exclude={"embedding"})
    if embedding is not None:
        body["embedding"] = embedding
    return body


@beartype
def _check_embedding_dim(
    settings: NavSettings,
    l1_embeddings: list[list[float] | None],
    l2_embeddings: list[list[float] | None],
) -> None:
    """Check that the embedding dimension matches `LAB03_EMBEDDING_DIM`.

    Otherwise ES rejects the write with a cryptic `dense_vector` error; we catch it
    earlier and point to the right setting (embedding model <-> index dimension).
    """
    for vector in (*l1_embeddings, *l2_embeddings):
        if vector is None:
            continue
        if len(vector) != settings.embedding_dim:
            raise ValueError(
                f"Embedding dimension {len(vector)} does not match "
                f"LAB03_EMBEDDING_DIM={settings.embedding_dim}. "
                "Check that EMBEDDING_MODEL matches the index dimension."
            )
        break


@beartype
def index_levels(
    levels: CorpusLevels,
    settings: NavSettings | None = None,
    *,
    client: SearchIndexClient | None = None,
    embed_fn: EmbeddingFn | None = None,
    with_embeddings: bool = True,
    refresh: bool = False,
) -> dict[str, int]:
    """Write L0/L1/L2 to ES idempotently. Return per-level record counts.

    `embed_fn` is the embedding function (OpenRouter by default). With
    `with_embeddings=False` (or an `embed_fn` that returns an empty vector) the
    `embedding` fields are not written — the deterministic, network-free mode.
    """
    cfg = settings if settings is not None else nav_settings()
    es = client if client is not None else es_client(cfg.base)
    embed = embed_fn if embed_fn is not None else (openrouter_embeddings(cfg) if with_embeddings else None)

    l1_embeddings: list[list[float] | None] = [None] * len(levels.l1)
    l2_embeddings: list[list[float] | None] = [None] * len(levels.l2)
    if embed is not None:
        if levels.l1:
            l1_embeddings = [list(vector) for vector in embed([s.summary for s in levels.l1])]
        if levels.l2:
            l2_embeddings = [list(vector) for vector in embed([f.text for f in levels.l2])]
        _check_embedding_dim(cfg, l1_embeddings, l2_embeddings)

    for doc in levels.l0:
        es.index(index=cfg.index_l0, id=doc.document_id, document=_document_l0(doc))
    for summary, vector in zip(levels.l1, l1_embeddings, strict=True):
        es.index(
            index=cfg.index_l1,
            id=summary.document_id,
            document=_document_l1(summary, vector),
        )
    for fragment, vector in zip(levels.l2, l2_embeddings, strict=True):
        es.index(
            index=cfg.index_l2,
            id=fragment.fragment_id,
            document=_document_l2(fragment, vector),
        )

    if refresh:
        es.indices.refresh(index=f"{cfg.index_l0},{cfg.index_l1},{cfg.index_l2}")

    return {"l0": len(levels.l0), "l1": len(levels.l1), "l2": len(levels.l2)}
