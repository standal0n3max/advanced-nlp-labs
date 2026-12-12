"""Запись L0/L1/L2 в Elasticsearch: идемпотентно по стабильным ID.

Идемпотентность достигается тем, что `_id` документа в ES равен стабильному ключу
уровня (`document_id` для L0/L1, `fragment_id` для L2). Повторный ingestion
неизменённого документа перезаписывает ту же запись, а не создаёт дубль.

Эмбеддинги считаются через `anlp_core.llm.build_embeddings` (OpenRouter,
`openai/text-embedding-3-small`, 1536). Функцию эмбеддингов можно передать явно —
тогда сеть не нужна (тесты, детерминированный прогон). Если эмбеддинги отключены,
векторные поля не заполняются, а text/keyword-часть индекса остаётся рабочей.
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

# Функция эмбеддингов: список текстов -> список векторов.
EmbeddingFn = Callable[[list[str]], list[list[float]]]


class IndexNamespace(Protocol):
    """Пространство `client.indices` (нужен только `refresh`)."""

    def refresh(self, index: str) -> object: ...


@runtime_checkable
class SearchIndexClient(Protocol):
    """Структурный контракт клиента ES для записи (позволяет подменять в тестах)."""

    indices: IndexNamespace

    def index(self, *, index: str, id: str, document: dict[str, object]) -> object: ...


@beartype
def openrouter_embeddings(settings: NavSettings) -> EmbeddingFn:
    """Функция эмбеддингов через OpenRouter (та же модель, что в остальных лабах)."""
    model = build_embeddings(settings.base)

    def embed(texts: list[str]) -> list[list[float]]:
        return [list(vector) for vector in model.embed_documents(texts)]

    return embed


@beartype
def _document_l0(doc: CorpusDocument) -> dict[str, object]:
    """Тело записи L0."""
    return doc.model_dump()


@beartype
def _document_l1(summary: DocSummary, embedding: list[float] | None) -> dict[str, object]:
    """Тело записи L1 (структура + опциональный эмбеддинг)."""
    body: dict[str, object] = summary.model_dump(exclude={"embedding"})
    if embedding is not None:
        body["embedding"] = embedding
    return body


@beartype
def _document_l2(fragment: Fragment, embedding: list[float] | None) -> dict[str, object]:
    """Тело записи L2 (текст + позиция + опциональный эмбеддинг)."""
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
    """Проверить, что размерность эмбеддингов совпадает с `LAB03_EMBEDDING_DIM`.

    Иначе ES отклонит запись с невнятной ошибкой `dense_vector` — ловим раньше
    и подсказываем правильную настройку (модель эмбеддингов ↔ размерность индекса).
    """
    for vector in (*l1_embeddings, *l2_embeddings):
        if vector is None:
            continue
        if len(vector) != settings.embedding_dim:
            raise ValueError(
                f"Размерность эмбеддинга {len(vector)} не совпадает с "
                f"LAB03_EMBEDDING_DIM={settings.embedding_dim}. "
                "Проверьте, что EMBEDDING_MODEL соответствует размерности индекса."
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
    """Записать L0/L1/L2 в ES идемпотентно. Вернуть счётчики записей по уровням.

    `embed_fn` — функция эмбеддингов (по умолчанию OpenRouter). При
    `with_embeddings=False` (или `embed_fn`, вернувшем пустой вектор) поля
    `embedding` не пишутся — это детерминированный режим без сети.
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
