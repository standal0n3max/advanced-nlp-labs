"""The six search combinations and L0 -> L1 -> L2 navigation (on MemoryBackend)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

from langchain_core.tools import BaseTool

from anlp_nav.config import CORPUS_ID, NavSettings, nav_settings
from anlp_core.config import Settings
from anlp_nav.levels import build_corpus_levels
from anlp_nav.search_tools import (
    EXHAUSTIVE_TOOL_NAMES,
    MemoryBackend,
    build_exhaustive_tools,
    build_search_tools,
)

from . import seed_corpus


def _embed(texts: list[str]) -> list[list[float]]:
    """A simple deterministic pseudo-embedding function (no network)."""
    vectors: list[list[float]] = []
    for text in texts:
        lowered = text.lower()
        vectors.append(
            [
                float(lowered.count("search")),
                float(lowered.count("index")),
                float(lowered.count("agent")),
                float(len(lowered) % 7),
            ]
        )
    return vectors


def _setup(tmp_path: Path) -> tuple[MemoryBackend, NavSettings]:
    """Build the corpus, the MemoryBackend, and settings for a test."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    levels = build_corpus_levels(data_dir, CORPUS_ID)
    settings = nav_settings(base=Settings(ANLP_LAB_ROOT=tmp_path))
    return MemoryBackend(levels, embed_fn=_embed), settings


def _tool(tools: list[BaseTool], name: str) -> BaseTool:
    """Find a tool by name."""
    for item in tools:
        if item.name == name:
            return item
    raise AssertionError(f"Tool not found: {name}")


def _call(tool: BaseTool, **kwargs: Any) -> dict[str, Any]:
    """Call a tool and parse its JSON response."""
    return cast(dict[str, Any], json.loads(tool.invoke(kwargs)))


def test_all_six_combinations_are_present(tmp_path: Path) -> None:
    """All six combinations exist: full-text/grep/vector x l1/l2, plus navigation."""
    backend, settings = _setup(tmp_path)
    tools = build_search_tools(backend, settings)
    names = {tool.name for tool in tools}
    assert {
        "full_text_search",
        "grep_search",
        "vector_search",
        "l0_list",
        "l1_structure",
        "l2_read",
        "l2_list_sections",
    } <= names
    # The six combinations are reachable through the level parameter.
    for mode in ("full_text_search", "grep_search", "vector_search"):
        for level in ("l1", "l2"):
            if mode == "grep_search":
                result = _call(_tool(tools, mode), level=level, substring="index")
            else:
                result = _call(_tool(tools, mode), level=level, query="search")
            assert result["ok"] is True, (mode, level, result)


def test_full_text_l1_and_l2(tmp_path: Path) -> None:
    """Full-text finds documents on L1 and fragments on L2."""
    backend, settings = _setup(tmp_path)
    tools = build_search_tools(backend, settings)
    l1 = _call(_tool(tools, "full_text_search"), level="l1", query="hybrid")
    assert l1["ok"] is True and l1["total"] >= 1
    l2 = _call(_tool(tools, "full_text_search"), level="l2", query="hybrid")
    assert l2["ok"] is True and l2["total"] >= 1
    assert all(hit["level"] == "l2" for hit in l2["hits"])


def test_grep_is_literal_not_ranked(tmp_path: Path) -> None:
    """grep is a literal, exactly matching substring — not a ranked result."""
    backend, settings = _setup(tmp_path)
    tools = build_search_tools(backend, settings)
    hit = _call(_tool(tools, "grep_search"), level="l2", substring="FACT-CONTROL")
    assert hit["ok"] is True and hit["total"] >= 1
    # The substring really is present in the snippet.
    assert all("fact-control" in item["snippet"].lower() for item in hit["hits"])
    # A nonexistent substring yields no false matches.
    empty = _call(_tool(tools, "grep_search"), level="l2", substring="nosuchsubstring")
    assert empty["total"] == 0


def test_vector_search_requires_embeddings(tmp_path: Path) -> None:
    """Vector search without embeddings returns a clear error."""
    data_dir = tmp_path / "data"
    seed_corpus.seed(data_dir)
    levels = build_corpus_levels(data_dir, CORPUS_ID)
    settings = nav_settings(base=Settings(ANLP_LAB_ROOT=tmp_path))
    backend = MemoryBackend(levels, embed_fn=None)
    tools = build_search_tools(backend, settings)
    result = _call(_tool(tools, "vector_search"), level="l2", query="search")
    assert result["ok"] is False
    assert "embedding" in str(result["error"]).lower()


def test_vector_search_works_with_embeddings(tmp_path: Path) -> None:
    """Vector search returns results ranked by cosine similarity."""
    backend, settings = _setup(tmp_path)
    tools = build_search_tools(backend, settings)
    result = _call(_tool(tools, "vector_search"), level="l2", query="vector search")
    assert result["ok"] is True and result["total"] >= 1
    scores = [hit["score"] for hit in result["hits"]]
    assert scores == sorted(scores, reverse=True)


def test_pagination_limits_response_not_total(tmp_path: Path) -> None:
    """Page size bounds one response, but total and the cursor let you read everything."""
    backend, settings = _setup(tmp_path)
    tools = build_search_tools(backend, settings)
    first = _call(_tool(tools, "full_text_search"), level="l2", query="section")
    assert first["ok"] is True
    assert first["returned"] <= settings.page_size
    assert first["total"] >= first["returned"]
    if first["next_cursor"] is not None:
        second = _call(
            _tool(tools, "full_text_search"), level="l2", query="section",
            cursor=first["next_cursor"],
        )
        assert second["returned"] >= 1


def test_complete_mode_returns_full_set(tmp_path: Path) -> None:
    """complete=True disables top-k and returns the whole set."""
    backend, settings = _setup(tmp_path)
    tools = build_search_tools(backend, settings)
    paged = _call(_tool(tools, "grep_search"), level="l2", substring="topic")
    full = _call(_tool(tools, "grep_search"), level="l2", substring="topic", complete=True)
    assert full["complete"] is True
    assert full["total"] == paged["total"]
    assert full["returned"] == full["total"]


def test_vector_complete_is_rejected(tmp_path: Path) -> None:
    """Vector search in complete=True mode is forbidden (a full scan without top-k)."""
    backend, settings = _setup(tmp_path)
    tools = build_search_tools(backend, settings)
    result = _call(_tool(tools, "vector_search"), level="l2", query="search", complete=True)
    assert result["ok"] is False


def test_scope_filters_by_folder(tmp_path: Path) -> None:
    """scope bounds the search to a folder (scope='storage')."""
    backend, settings = _setup(tmp_path)
    tools = build_search_tools(backend, settings)
    scoped = _call(_tool(tools, "grep_search"), level="l2", substring="FACT-CONTROL", scope="storage")
    assert scoped["ok"] is True
    assert all(hit["path"].startswith("storage/") for hit in scoped["hits"])


def test_l0_list_pagination(tmp_path: Path) -> None:
    """The L0 listing is paginable and covers the whole corpus."""
    backend, settings = _setup(tmp_path)
    tools = build_search_tools(backend, settings)
    first = _call(_tool(tools, "l0_list"))
    assert first["ok"] is True
    assert first["returned"] <= settings.page_size
    assert first["total"] >= 40
    full = _call(_tool(tools, "l0_list"), complete=True)
    assert full["returned"] == full["total"] >= 40


def test_navigation_l1_structure_and_l2_read(tmp_path: Path) -> None:
    """L1 -> L2 navigation: document structure and reading a fragment with neighbors."""
    backend, settings = _setup(tmp_path)
    tools = build_search_tools(backend, settings)
    documents = _call(_tool(tools, "l0_list"), complete=True)["documents"]
    document_id = documents[0]["document_id"]
    structure = _call(_tool(tools, "l1_structure"), document_id=document_id)
    assert structure["ok"] is True
    assert structure["structure"]
    sections = _call(_tool(tools, "l2_list_sections"), document_id=document_id)
    assert sections["ok"] is True
    with_fragments = [s for s in sections["sections"] if s["fragment_ids"]]
    assert with_fragments
    fragment_id = with_fragments[0]["fragment_ids"][0]
    read = _call(_tool(tools, "l2_read"), fragment_id=fragment_id)
    assert read["ok"] is True
    assert read["fragment"]["fragment_id"] == fragment_id
    assert read["neighbors"]


def test_exhaustive_tools_exclude_vector(tmp_path: Path) -> None:
    """The exhaustive set has no vector search (no top-k)."""
    backend, settings = _setup(tmp_path)
    names = {tool.name for tool in build_exhaustive_tools(backend, settings)}
    assert names == set(EXHAUSTIVE_TOOL_NAMES)
    assert "vector_search" not in names


def test_exhaustive_full_text_and_grep_are_untruncated(tmp_path: Path) -> None:
    """In the exhaustive set, full-text/grep are available in complete mode (no top-k)."""
    backend, settings = _setup(tmp_path)
    tools = build_exhaustive_tools(backend, settings)
    full = _call(_tool(tools, "full_text_search"), level="l2", query="section", complete=True)
    assert full["ok"] is True and full["complete"] is True
    assert full["returned"] == full["total"]
    grep = _call(_tool(tools, "grep_search"), level="l2", substring="section", complete=True)
    assert grep["ok"] is True and grep["complete"] is True
    assert grep["returned"] == grep["total"]
