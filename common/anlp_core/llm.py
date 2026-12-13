"""LLM and embedding factories: the single place to switch the model (OpenRouter).

Keeping the models in one place lets Lab 01-04 share one configuration.
`build_chat_model` returns a tool-calling model; `build_embeddings` returns an
embedding model (Lab 03 needs it for L1/L2 vector search).
"""

from __future__ import annotations

from beartype import beartype
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from pydantic import SecretStr

from anlp_core.config import Settings, get_settings


@beartype
def build_chat_model(settings: Settings | None = None, *, temperature: float = 0.0) -> ChatOpenAI:
    """Build a `ChatOpenAI` pointed at OpenRouter."""
    cfg = settings if settings is not None else get_settings()
    if not cfg.openrouter_api_key:
        raise RuntimeError(
            "OPENROUTER_API_KEY is not set. Copy .env.example to .env and add the key."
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
    """Build an embedding model through the same OpenAI-compatible endpoint."""
    cfg = settings if settings is not None else get_settings()
    if not cfg.openrouter_api_key:
        raise RuntimeError(
            "OPENROUTER_API_KEY is not set. Copy .env.example to .env and add the key."
        )
    return OpenAIEmbeddings(
        model=cfg.embedding_model,
        api_key=SecretStr(cfg.openrouter_api_key),
        base_url=cfg.llm_base_url,
        check_embedding_ctx_length=False,
    )
