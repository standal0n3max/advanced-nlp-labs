"""Фабрика LLM: единая точка смены модели (OpenRouter, OpenAI-совместимый API).

Держим модель в одном месте, чтобы Lab 01-04 использовали одну конфигурацию.
"""

from __future__ import annotations

from beartype import beartype
from langchain_openai import ChatOpenAI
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
