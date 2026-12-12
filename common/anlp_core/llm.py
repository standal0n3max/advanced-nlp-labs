"""Фабрики LLM и embeddings: единая точка смены модели (OpenRouter).

Держим модели в одном месте, чтобы Lab 01-04 использовали одну конфигурацию.
`build_chat_model` — модель с tool calling; `build_embeddings` — модель эмбеддингов
(нужна Lab 03 для L1/L2 векторного поиска).
"""

from __future__ import annotations

from beartype import beartype
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from pydantic import SecretStr

from anlp_core.config import Settings, get_settings


@beartype
def build_chat_model(settings: Settings | None = None, *, temperature: float = 0.0) -> ChatOpenAI:
    """Собрать `ChatOpenAI`, направленный на OpenRouter."""
    cfg = settings if settings is not None else get_settings()
    if not cfg.openrouter_api_key:
        raise RuntimeError(
            "OPENROUTER_API_KEY не задан. Скопируйте .env.example в .env и укажите ключ."
        )
    return ChatOpenAI(
        model=cfg.llm_model,
        api_key=SecretStr(cfg.openrouter_api_key),
        base_url=cfg.llm_base_url,
        temperature=temperature,
        timeout=120,
        max_retries=2,
    )


@beartype
def build_embeddings(settings: Settings | None = None) -> OpenAIEmbeddings:
    """Собрать модель эмбеддингов через тот же OpenAI-совместимый endpoint."""
    cfg = settings if settings is not None else get_settings()
    if not cfg.openrouter_api_key:
        raise RuntimeError(
            "OPENROUTER_API_KEY не задан. Скопируйте .env.example в .env и укажите ключ."
        )
    return OpenAIEmbeddings(
        model=cfg.embedding_model,
        api_key=SecretStr(cfg.openrouter_api_key),
        base_url=cfg.llm_base_url,
        check_embedding_ctx_length=False,
    )
