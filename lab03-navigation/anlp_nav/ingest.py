"""M2 — agentic ingestion: организация корпуса и построение L0/L1/L2.

Переиспользуем Lab 01 (`build_organizer_agent`) и Lab 02 (`build_harness`): свой
ReAct-цикл не пишем. Два уровня работы:

- **Детерминированное ядро** (`ingest_folder`): осмотр папки, регистрация в каталоге,
  построение L0/L1/L2 и запись в ES. Работает без LLM — это основа прогонов 1–2.
- **Agentic-надстройка** (`build_ingestion_agent` + `run_ingestion`): агент осматривает
  разрешённую папку, организует файлы (organizer/catalog/move), после чего
  детерминированный код валидирует ID/позиции/схемы и пишет уровни в ES.

Идемпотентность: `document_id` выводится из относительного пути, `fragment_id` — по
формуле Lab 01; запись в ES идёт по стабильным `_id`, поэтому повторный ingestion
неизменённых входов не создаёт дублей.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from beartype import beartype

from anlp_core.config import Settings
from anlp_core.paths import safe_path
from anlp_harness.harness import build_harness
from anlp_nav.config import CORPUS_ID, NavSettings, nav_settings
from anlp_nav.index import EmbeddingFn, SearchIndexClient, index_levels
from anlp_nav.levels import (
    CorpusLevels,
    build_corpus_levels,
    default_document_id,
    iter_corpus_files,
    validate_levels,
)

# Инструкция ingestion-агенту (какие выборы он делает содержательно).
INGESTION_PROMPT = """Ты — ingestion-агент корпуса Lab 03.

Задача: осмотреть разрешённую папку новых файлов и организовать их в корпус.

Что сделать:
1. Осмотри папку `{folder}` инструментом ls (не выходи за её пределы).
2. Для каждого документа реши по СОДЕРЖИМОМУ, к какой теме он относится, и перемести
   его в `workspace/data/<тема>/` инструментом move. Имя файла — латиницей.
3. Зарегистрируй документ в каталоге (catalog_upsert) и выставь статус indexed.
4. Не перезаписывай существующие файлы молча; при конфликте имён предложи новое имя.

Границы секций и содержание сводки L1 агент выбирает содержательно — разные документы
получают разные решения. Детерминированный код затем проверит ID/позиции/схемы и
запишет L0/L1/L2 в Elasticsearch.
"""


@dataclass
class IngestionResult:
    """Результат ingestion: сколько документов/фрагментов записано."""

    documents: int
    fragments: int
    skipped: int
    levels: CorpusLevels


@beartype
def ingest_folder(
    folder: Path,
    settings: NavSettings | None = None,
    *,
    client: SearchIndexClient | None = None,
    embed_fn: EmbeddingFn | None = None,
    with_embeddings: bool = True,
    refresh: bool = True,
    exclude_dirs: tuple[str, ...] = (),
) -> IngestionResult:
    """Детерминированно построить L0/L1/L2 по корпусу и записать в ES.

    `folder` — корень корпуса (`workspace/data`). Уже организованные файлы
    переиндексируются идемпотентно; неизменённые документы дают те же ID.

    `exclude_dirs` (по умолчанию пусто) — аддитивный фильтр каталогов корпуса: Lab 04
    исключает служебную папку отчётов `_reports/` из входных данных анализа.
    """
    cfg = settings if settings is not None else nav_settings()
    levels = build_corpus_levels(folder, CORPUS_ID, exclude_dirs=exclude_dirs)
    validate_levels(levels)
    counts = index_levels(
        levels,
        cfg,
        client=client,
        embed_fn=embed_fn,
        with_embeddings=with_embeddings,
        refresh=refresh,
    )
    return IngestionResult(
        documents=counts["l0"], fragments=counts["l2"], skipped=0, levels=levels
    )


@beartype
def new_files(folder: Path) -> list[Path]:
    """Новые файлы в папке (не входящие в уже построенный корпус — все документы папки)."""
    return iter_corpus_files(folder)


@beartype
async def build_ingestion_agent(
    settings: Settings | None = None,
    *,
    chat_model: Any | None = None,
    checkpointer: Any | None = None,
    tracer: Any | None = None,
    include_mcp: bool = True,
) -> Any:
    """Собрать ingestion-агента (Lab 01 organizer + Lab 02 harness) для навигации.

    Возвращает `Harness` (агент + бюджеты + артефакты + состояние), ingestion идёт
    внутри харнесса. `settings` передаётся явно (изоляция путей Lab 03).
    """
    cfg = settings if settings is not None else nav_settings().base
    return await build_harness(
        cfg,
        chat_model=chat_model,
        checkpointer=checkpointer,
        tracer=tracer,
        include_mcp=include_mcp,
    )


@beartype
async def run_ingestion(
    folder: Path,
    settings: Settings | None = None,
    *,
    chat_model: Any | None = None,
    tracer: Any | None = None,
    thread_id: str = "ingest",
    exclude_dirs: tuple[str, ...] = (),
) -> IngestionResult:
    """Agentic ingestion: агент организует папку, затем код строит уровни и пишет в ES.

    Папка должна лежать внутри `workspace` (проверяется через `safe_path`).

    `exclude_dirs` (по умолчанию пусто) пробрасывается в `ingest_folder`: Lab 04
    исключает служебную папку отчётов `_reports/`, чтобы отчёты не попадали в
    `anlp_l0` и не становились входными данными анализа (ТЗ Lab 04:509).
    """
    cfg = settings if settings is not None else nav_settings().base
    root = cfg.workspace_root
    target = safe_path(root, str(folder), must_exist=True)
    harness = await build_ingestion_agent(cfg, chat_model=chat_model, tracer=tracer)
    prompt = INGESTION_PROMPT.format(folder=target.relative_to(root).as_posix())
    await harness.run_turn(prompt, thread_id=thread_id)
    # Агент организовал файлы в `workspace/data/<тема>/`; индексируем организованный
    # корпус (идемпотентно — уже проиндексированные документы не дублируются).
    nav_cfg = nav_settings(base=cfg)
    return ingest_folder(nav_cfg.data_dir, nav_cfg, exclude_dirs=exclude_dirs)


@beartype
def document_id_for(relative_path: str) -> str:
    """Стабильный document_id для относительного пути (совместим с построением уровней)."""
    return default_document_id(relative_path)


__all__ = [
    "INGESTION_PROMPT",
    "IngestionResult",
    "build_ingestion_agent",
    "document_id_for",
    "ingest_folder",
    "new_files",
    "run_ingestion",
]
