"""Agentic ingestion: organizing the corpus and building L0/L1/L2.

We reuse Lab 01 (`build_organizer_agent`) and Lab 02 (`build_harness`) rather than writing
our own ReAct loop. Two levels of work:

- **Deterministic core** (`ingest_folder`): scan a folder, register it in the catalog,
  build L0/L1/L2, and write to ES. Works without an LLM — the basis of the first runs.
- **Agentic layer** (`build_ingestion_agent` + `run_ingestion`): an agent inspects an
  allowed folder and organizes the files (organizer/catalog/move); deterministic code then
  validates IDs/positions/schemas and writes the levels to ES.

Idempotency: `document_id` is derived from the relative path, `fragment_id` follows the
Lab 01 formula, and ES writes use stable `_id`s, so re-ingesting unchanged inputs creates
no duplicates.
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

# The instruction given to the ingestion agent (the choices it makes on content).
INGESTION_PROMPT = """You are the Lab 03 corpus ingestion agent.

Task: inspect the allowed folder of new files and organize them into the corpus.

Steps:
1. Inspect the folder `{folder}` with the ls tool (do not leave it).
2. For each document, decide from its CONTENT which topic it belongs to, and move it to
   `workspace/data/<topic>/` with the move tool. Use a Latin file name.
3. Register the document in the catalog (catalog_upsert) and set the status to indexed.
4. Never silently overwrite existing files; on a name conflict, propose a new name.

Section boundaries and the content of the L1 summary are the agent's content decisions —
different documents get different answers. Deterministic code then validates
IDs/positions/schemas and writes L0/L1/L2 to Elasticsearch.
"""


@dataclass
class IngestionResult:
    """The ingestion result: how many documents/fragments were written."""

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
    """Build L0/L1/L2 from the corpus deterministically and write them to ES.

    `folder` is the corpus root (`workspace/data`). Already-organized files are
    re-indexed idempotently; unchanged documents yield the same IDs.

    `exclude_dirs` (empty by default) is an additive filter of corpus directories: Lab 04
    excludes the service `_reports/` folder from the analysis inputs.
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
    """The new files in a folder (every document of the folder, whether or not yet indexed)."""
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
    """Build the ingestion agent (Lab 01 organizer + Lab 02 harness) for navigation.

    Returns a `Harness` (agent + budgets + artifacts + state); ingestion runs inside the
    harness. `settings` is passed explicitly (Lab 03 path isolation).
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
    """Agentic ingestion: the agent organizes a folder, then code builds the levels and writes ES.

    The folder must be inside `workspace` (checked via `safe_path`).

    `exclude_dirs` (empty by default) is forwarded to `ingest_folder`: Lab 04 excludes the
    service `_reports/` folder so that reports never reach `anlp_l0` and never become
    analysis inputs.
    """
    cfg = settings if settings is not None else nav_settings().base
    root = cfg.workspace_root
    target = safe_path(root, str(folder), must_exist=True)
    harness = await build_ingestion_agent(cfg, chat_model=chat_model, tracer=tracer)
    prompt = INGESTION_PROMPT.format(folder=target.relative_to(root).as_posix())
    await harness.run_turn(prompt, thread_id=thread_id)
    # The agent organized the files under `workspace/data/<topic>/`; index the organized
    # corpus (idempotently — already-indexed documents are not duplicated).
    nav_cfg = nav_settings(base=cfg)
    return ingest_folder(nav_cfg.data_dir, nav_cfg, exclude_dirs=exclude_dirs)


@beartype
def document_id_for(relative_path: str) -> str:
    """A stable document_id for a relative path (compatible with level building)."""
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
