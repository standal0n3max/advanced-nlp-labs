"""Lab 03 search tools: 6 combinations + L0 -> L1 -> L2 navigation.

Six combinations: **full-text / grep / vector** x **L1 / L2**.

- **full-text** — ranked search (ES `match`/`multi_match`; in memory, by tokens).
- **grep** — a literal substring, **not** a ranked result, with exact line numbers
  (the substring is verified in code over the retrieved records).
- **vector** — kNN over `dense_vector` (in memory, cosine over embeddings).

Navigation: `l0_list`/`l0_enumerate` (pagination), `l1_structure(document_id)`,
`l2_read(fragment_id)` + neighbors, `l2_list_sections(document_id)`.

The tools work through the **structural contract** `SearchBackend` (a Protocol):
- `ElasticBackend` — real Elasticsearch (production/real runs);
- `MemoryBackend` — a deterministic backend over built L0/L1/L2 (tests, the fake-ES mock).

Pagination: `page_size` bounds **one response**, not the overall result; the cursor
(`next_cursor`) lets you read everything. For exhaustive scans, the flag `complete=True`
disables top-k and returns the full set (vector search is unavailable in this mode —
which is essential for a "full scan").
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from beartype import beartype
from langchain_core.tools import BaseTool, tool

from anlp_nav.config import NavSettings, nav_settings
from anlp_nav.index import EmbeddingFn
from anlp_nav.levels import CorpusLevels
from anlp_nav.schemas import CorpusDocument, DocSummary, Fragment

Level = Literal["l1", "l2"]

# The upper bound of a "complete" (untruncated) set: a guard against an unbounded response.
MAX_COMPLETE_HITS = 10_000

# The snippet length in a tool response.
SNIPPET_CHARS = 300


@beartype
def _tokens(text: str) -> list[str]:
    """Lowercased text tokens (for in-memory full-text)."""
    return [token for token in re.split(r"[^\w]+", text.lower()) if token]


@dataclass
class SearchHit:
    """One match: the level ID, a document/section reference, and the line position."""

    level: Level
    hit_id: str
    document_id: str
    score: float
    snippet: str
    path: str
    start_line: int
    end_line: int
    section_id: str
    position: int

    def to_dict(self) -> dict[str, object]:
        """A JSON-compatible view."""
        return {
            "level": self.level,
            "id": self.hit_id,
            "document_id": self.document_id,
            "score": round(self.score, 6),
            "snippet": self.snippet,
            "path": self.path,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "section_id": self.section_id,
            "position": self.position,
        }


@dataclass
class SearchResultPage:
    """A result page: matches, total count, cursor, and completeness flag."""

    hits: list[SearchHit]
    total: int
    page: int
    page_size: int
    next_cursor: str | None
    complete: bool
    mode: str

    def to_dict(self) -> dict[str, object]:
        """A JSON-compatible view of the page."""
        return {
            "mode": self.mode,
            "total": self.total,
            "page": self.page,
            "page_size": self.page_size,
            "returned": len(self.hits),
            "complete": self.complete,
            "next_cursor": self.next_cursor,
            "hits": [hit.to_dict() for hit in self.hits],
        }


@runtime_checkable
class SearchBackend(Protocol):
    """The structural contract of a search backend (ES or in-memory)."""

    @property
    def supports_vector(self) -> bool: ...

    def full_text(
        self, level: Level, query: str, *, scope: str | None, page: int,
        page_size: int, complete: bool, cursor: str | None,
    ) -> SearchResultPage: ...

    def grep(
        self, level: Level, substring: str, *, scope: str | None, page: int,
        page_size: int, complete: bool, cursor: str | None,
    ) -> SearchResultPage: ...

    def vector(
        self, level: Level, query: str, *, scope: str | None, page: int,
        page_size: int, complete: bool, cursor: str | None,
    ) -> SearchResultPage: ...

    def list_l0(
        self, *, page: int, page_size: int, complete: bool, cursor: str | None,
    ) -> tuple[list[CorpusDocument], int, str | None]: ...

    def get_l1(self, document_id: str) -> DocSummary | None: ...

    def get_fragment(self, fragment_id: str) -> Fragment | None: ...

    def fragments_of_document(self, document_id: str) -> list[Fragment]: ...

    def neighbors(self, fragment_id: str, radius: int) -> list[Fragment]: ...


# --- In-memory backend (tests, the fake-ES mock) ---


class MemoryBackend:
    """Search over already-built L0/L1/L2 without Elasticsearch.

    Full-text ranking is by the number of matched tokens; grep is a literal substring;
    vector is cosine over embeddings (requires an `embed_fn`). The result order is
    deterministic.
    """

    def __init__(self, levels: CorpusLevels, embed_fn: EmbeddingFn | None = None) -> None:
        self._l0 = list(levels.l0)
        self._l1 = list(levels.l1)
        self._l2 = list(levels.l2)
        self._embed_fn = embed_fn
        self._l1_by_doc = {summary.document_id: summary for summary in self._l1}
        self._l2_by_id = {fragment.fragment_id: fragment for fragment in self._l2}
        self._l2_by_doc: dict[str, list[Fragment]] = {}
        for fragment in self._l2:
            self._l2_by_doc.setdefault(fragment.document_id, []).append(fragment)
        for fragments in self._l2_by_doc.values():
            fragments.sort(key=lambda item: item.position)
        self._doc_by_id = {doc.document_id: doc for doc in self._l0}
        self._l1_embeddings = self._embed_texts([s.summary for s in self._l1])
        self._l2_embeddings = self._embed_texts([f.text for f in self._l2])

    @property
    def supports_vector(self) -> bool:
        """Whether vector search is available (requires an embedding function)."""
        return self._embed_fn is not None

    def _embed_texts(self, texts: list[str]) -> list[list[float]] | None:
        """Compute embeddings for a list of texts (or `None` without a function)."""
        if self._embed_fn is None or not texts:
            return None
        return [list(vector) for vector in self._embed_fn(texts)]

    def _scope_filter(self, path: str, scope: str | None) -> bool:
        """Whether the path falls inside the scope (folder/file/prefix)."""
        if scope is None or scope in ("", "*", "."):
            return True
        return path == scope or path.startswith(scope.rstrip("/") + "/")

    def _paginate(
        self, hits: list[SearchHit], *, page: int, page_size: int, complete: bool, mode: str
    ) -> SearchResultPage:
        """Slice the sorted matches into a page by an offset cursor."""
        total = len(hits)
        if complete:
            return SearchResultPage(
                hits=hits, total=total, page=1, page_size=len(hits) or page_size,
                next_cursor=None, complete=True, mode=mode,
            )
        start = max(0, (page - 1) * page_size)
        window = hits[start : start + page_size]
        next_cursor = str(start + page_size) if start + page_size < total else None
        return SearchResultPage(
            hits=window, total=total, page=page, page_size=page_size,
            next_cursor=next_cursor, complete=False, mode=mode,
        )

    def _fulltext_l1(self, query: str, scope: str | None) -> list[SearchHit]:
        """Ranked search over L1 (summary + section titles)."""
        tokens = _tokens(query)
        hits: list[SearchHit] = []
        for summary in self._l1:
            path = self._doc_by_id[summary.document_id].path
            if not self._scope_filter(path, scope):
                continue
            haystack = summary.summary + " " + " ".join(s.title for s in summary.structure)
            doc_tokens = set(_tokens(haystack))
            score = float(sum(1 for token in tokens if token in doc_tokens))
            if score <= 0:
                continue
            hits.append(
                SearchHit(
                    level="l1", hit_id=summary.document_id, document_id=summary.document_id,
                    score=score, snippet=summary.summary[:SNIPPET_CHARS], path=path,
                    start_line=1, end_line=1, section_id="", position=0,
                )
            )
        return sorted(hits, key=lambda h: (-h.score, h.path))

    def _fulltext_l2(self, query: str, scope: str | None) -> list[SearchHit]:
        """Ranked search over L2 (fragment text)."""
        tokens = _tokens(query)
        hits: list[SearchHit] = []
        for fragment in self._l2:
            if not self._scope_filter(fragment.path, scope):
                continue
            doc_tokens = set(_tokens(fragment.text))
            score = float(sum(1 for token in tokens if token in doc_tokens))
            if score <= 0:
                continue
            hits.append(self._l2_hit(fragment, score))
        return sorted(hits, key=lambda h: (-h.score, h.path, h.start_line))

    def _l2_hit(self, fragment: Fragment, score: float) -> SearchHit:
        """Build a `SearchHit` from an L2 fragment."""
        return SearchHit(
            level="l2", hit_id=fragment.fragment_id, document_id=fragment.document_id,
            score=score, snippet=fragment.text[:SNIPPET_CHARS], path=fragment.path,
            start_line=fragment.start_line, end_line=fragment.end_line,
            section_id=fragment.section_id, position=fragment.position,
        )

    def _grep_l1(self, substring: str, scope: str | None) -> list[SearchHit]:
        """A literal substring in L1 (summary/structure)."""
        needle = substring.lower()
        hits: list[SearchHit] = []
        for summary in self._l1:
            path = self._doc_by_id[summary.document_id].path
            if not self._scope_filter(path, scope):
                continue
            titles = [section.title for section in summary.structure]
            matched = needle in summary.summary.lower() or any(needle in t.lower() for t in titles)
            if not matched:
                continue
            snippet = summary.summary[:SNIPPET_CHARS]
            for title in titles:
                if needle in title.lower():
                    snippet = f"[section] {title}"
                    break
            hits.append(
                SearchHit(
                    level="l1", hit_id=summary.document_id, document_id=summary.document_id,
                    score=0.0, snippet=snippet, path=path, start_line=1, end_line=1,
                    section_id="", position=0,
                )
            )
        return sorted(hits, key=lambda h: h.path)

    def _grep_l2(self, substring: str, scope: str | None) -> list[SearchHit]:
        """A literal substring in L2 (exact fragments/lines)."""
        needle = substring.lower()
        hits: list[SearchHit] = []
        for fragment in self._l2:
            if not self._scope_filter(fragment.path, scope):
                continue
            if needle in fragment.text.lower():
                hits.append(self._l2_hit(fragment, 0.0))
        return sorted(hits, key=lambda h: (h.path, h.start_line))

    def _vector(self, level: Level, query: str) -> list[SearchHit]:
        """Cosine kNN on the chosen level."""
        assert self._embed_fn is not None
        query_vector = [float(value) for value in self._embed_fn([query])[0]]
        if level == "l1":
            embeddings = self._l1_embeddings
            assert embeddings is not None
            hits: list[SearchHit] = []
            for index, summary in enumerate(self._l1):
                score = self._cosine(query_vector, embeddings[index])
                hits.append(
                    SearchHit(
                        level="l1", hit_id=summary.document_id, document_id=summary.document_id,
                        score=score, snippet=summary.summary[:SNIPPET_CHARS],
                        path=self._doc_by_id[summary.document_id].path,
                        start_line=1, end_line=1, section_id="", position=0,
                    )
                )
        else:
            embeddings = self._l2_embeddings
            assert embeddings is not None
            hits = []
            for index, fragment in enumerate(self._l2):
                score = self._cosine(query_vector, embeddings[index])
                hits.append(self._l2_hit(fragment, score))
        return sorted(hits, key=lambda h: -h.score)

    @staticmethod
    def _cosine(left: list[float], right: list[float]) -> float:
        """Cosine similarity of two vectors."""
        dot = sum(a * b for a, b in zip(left, right, strict=False))
        norm_left = sum(a * a for a in left) ** 0.5
        norm_right = sum(b * b for b in right) ** 0.5
        if norm_left == 0.0 or norm_right == 0.0:
            return 0.0
        return float(dot / (norm_left * norm_right))

    def full_text(
        self, level: Level, query: str, *, scope: str | None, page: int,
        page_size: int, complete: bool, cursor: str | None,
    ) -> SearchResultPage:
        """Ranked search over a level."""
        hits = self._fulltext_l1(query, scope) if level == "l1" else self._fulltext_l2(query, scope)
        return self._paginate(hits, page=page, page_size=page_size, complete=complete, mode="full-text")

    def grep(
        self, level: Level, substring: str, *, scope: str | None, page: int,
        page_size: int, complete: bool, cursor: str | None,
    ) -> SearchResultPage:
        """Literal search over a level."""
        hits = self._grep_l1(substring, scope) if level == "l1" else self._grep_l2(substring, scope)
        return self._paginate(hits, page=page, page_size=page_size, complete=complete, mode="grep")

    def vector(
        self, level: Level, query: str, *, scope: str | None, page: int,
        page_size: int, complete: bool, cursor: str | None,
    ) -> SearchResultPage:
        """Vector search over a level (requires `embed_fn`)."""
        if not self.supports_vector:
            raise ValueError("Vector search unavailable: no embedding function is set")
        hits = self._vector(level, query)
        if scope is not None:
            hits = [hit for hit in hits if self._scope_filter(hit.path, scope)]
        return self._paginate(hits, page=page, page_size=page_size, complete=complete, mode="vector")

    def list_l0(
        self, *, page: int, page_size: int, complete: bool, cursor: str | None,
    ) -> tuple[list[CorpusDocument], int, str | None]:
        """The L0 listing (paginable)."""
        documents = sorted(self._l0, key=lambda doc: doc.path)
        if complete:
            return documents, len(documents), None
        start = max(0, (page - 1) * page_size)
        window = documents[start : start + page_size]
        next_cursor = str(start + page_size) if start + page_size < len(documents) else None
        return window, len(documents), next_cursor

    def get_l1(self, document_id: str) -> DocSummary | None:
        """The document's L1 summary."""
        return self._l1_by_doc.get(document_id)

    def get_fragment(self, fragment_id: str) -> Fragment | None:
        """An L2 fragment by ID."""
        return self._l2_by_id.get(fragment_id)

    def fragments_of_document(self, document_id: str) -> list[Fragment]:
        """All L2 fragments of a document, in order."""
        return list(self._l2_by_doc.get(document_id, []))

    def neighbors(self, fragment_id: str, radius: int) -> list[Fragment]:
        """Neighboring fragments (+/- radius) inside the document."""
        fragment = self._l2_by_id.get(fragment_id)
        if fragment is None:
            return []
        fragments = self._l2_by_doc.get(fragment.document_id, [])
        index = next((i for i, item in enumerate(fragments) if item.fragment_id == fragment_id), -1)
        if index < 0:
            return []
        return fragments[max(0, index - radius) : index + radius + 1]


# --- LangChain tools over the backend ---


@beartype
def _json(payload: dict[str, object]) -> str:
    """A JSON tool response (Cyrillic is not escaped)."""
    return json.dumps(payload, ensure_ascii=False)


@beartype
def _page_size(cfg: NavSettings, override: int | None) -> int:
    """The page size: an explicit tool parameter or the lab setting."""
    if override is not None and override > 0:
        return override
    return cfg.page_size


@beartype
def _parse_cursor(cursor: str | None, page: int) -> int:
    """The page number: a string cursor (offset+1) takes priority over `page`."""
    if cursor:
        try:
            offset = int(cursor)
            return offset // 1 + 1 if offset > 0 else 1
        except ValueError:
            return page
    return page


@beartype
def _level(value: str) -> Level | None:
    """Validate and narrow a level string to `Level` (`l1`/`l2`)."""
    if value == "l1":
        return "l1"
    if value == "l2":
        return "l2"
    return None


@beartype
def build_search_tools(
    backend: SearchBackend, settings: NavSettings | None = None
) -> list[BaseTool]:
    """Assemble the 6 search tools (full-text/grep/vector x L1/L2) + navigation.

    The tools take a `level` (`l1`/`l2`), an optional `scope` (folder/file), pagination
    (`page`/`cursor`), and the `complete` flag (full output without top-k — for
    exhaustive scans). Vector search is unavailable in `complete=True` mode.
    """
    cfg = settings if settings is not None else nav_settings()

    @tool
    def full_text_search(
        level: str, query: str, scope: str = "", page: int = 1, cursor: str = "",
        complete: bool = False,
    ) -> str:
        """Ranked full-text search over level l1| l2. Returns IDs, snippets, and positions."""
        parsed = _level(level)
        if parsed is None:
            return _json({"ok": False, "error": "level must be l1 or l2"})
        result = backend.full_text(
            parsed, query, scope=scope or None, page=page,
            page_size=_page_size(cfg, None), complete=complete, cursor=cursor or None,
        )
        return _json({"ok": True, **result.to_dict()})

    @tool
    def grep_search(
        level: str, substring: str, scope: str = "", page: int = 1, cursor: str = "",
        complete: bool = False,
    ) -> str:
        """Literal substring search over level l1| l2 (not a ranked result). Exact lines."""
        parsed = _level(level)
        if parsed is None:
            return _json({"ok": False, "error": "level must be l1 or l2"})
        if substring == "":
            return _json({"ok": False, "error": "Empty search pattern"})
        result = backend.grep(
            parsed, substring, scope=scope or None, page=page,
            page_size=_page_size(cfg, None), complete=complete, cursor=cursor or None,
        )
        return _json({"ok": True, **result.to_dict()})

    @tool
    def vector_search(
        level: str, query: str, scope: str = "", page: int = 1, cursor: str = "",
        complete: bool = False,
    ) -> str:
        """Vector (semantic) search over level l1| l2. Requires embeddings."""
        parsed = _level(level)
        if parsed is None:
            return _json({"ok": False, "error": "level must be l1 or l2"})
        if not backend.supports_vector:
            return _json({"ok": False, "error": "Vector search unavailable (no embeddings)"})
        if complete:
            return _json(
                {
                    "ok": False,
                    "error": "complete=True is incompatible with vector search: "
                    "a full scan does not use vector filtering",
                }
            )
        result = backend.vector(
            parsed, query, scope=scope or None, page=page,
            page_size=_page_size(cfg, None), complete=False, cursor=cursor or None,
        )
        return _json({"ok": True, **result.to_dict()})

    @tool
    def l0_list(page: int = 1, cursor: str = "", complete: bool = False) -> str:
        """The L0 corpus listing by page: document_id, path, title, category."""
        documents, total, next_cursor = backend.list_l0(
            page=page, page_size=_page_size(cfg, None), complete=complete, cursor=cursor or None
        )
        return _json(
            {
                "ok": True,
                "total": total,
                "page": page,
                "returned": len(documents),
                "complete": complete,
                "next_cursor": next_cursor,
                "documents": [doc.model_dump() for doc in documents],
            }
        )

    @tool
    def l1_structure(document_id: str) -> str:
        """The document's L1 structure and summary (sections with L2 line-range references)."""
        summary = backend.get_l1(document_id)
        if summary is None:
            return _json({"ok": False, "error": f"L1 not found: {document_id}"})
        return _json({"ok": True, **summary.model_dump(exclude={"embedding"})})

    @tool
    def l2_read(fragment_id: str, radius: int = 1) -> str:
        """Read an L2 fragment by ID and its neighbors (+/- radius) inside the document."""
        fragment = backend.get_fragment(fragment_id)
        if fragment is None:
            return _json({"ok": False, "error": f"L2 not found: {fragment_id}"})
        neighbors = backend.neighbors(fragment_id, radius)
        return _json(
            {
                "ok": True,
                "fragment": fragment.model_dump(exclude={"embedding"}),
                "neighbors": [item.model_dump(exclude={"embedding"}) for item in neighbors],
            }
        )

    @tool
    def l2_list_sections(document_id: str) -> str:
        """The document's sections and their L2 fragments (L1 -> L2 navigation by section)."""
        summary = backend.get_l1(document_id)
        if summary is None:
            return _json({"ok": False, "error": f"L1 not found: {document_id}"})
        fragments = backend.fragments_of_document(document_id)
        by_section: dict[str, list[str]] = {}
        for fragment in fragments:
            by_section.setdefault(fragment.section_id, []).append(fragment.fragment_id)
        return _json(
            {
                "ok": True,
                "document_id": document_id,
                "sections": [
                    {
                        "section_id": section.section_id,
                        "title": section.title,
                        "start_line": section.start_line,
                        "end_line": section.end_line,
                        "fragment_ids": by_section.get(section.section_id, []),
                    }
                    for section in summary.structure
                ],
            }
        )

    return [
        full_text_search,
        grep_search,
        vector_search,
        l0_list,
        l1_structure,
        l2_read,
        l2_list_sections,
    ]


# The tool names the main/deep agents receive (all 6 + navigation).
MAIN_TOOL_NAMES: tuple[str, ...] = (
    "full_text_search",
    "grep_search",
    "vector_search",
    "l0_list",
    "l1_structure",
    "l2_read",
    "l2_list_sections",
)

# The exhaustive set: enumeration, L1/L2 reading, and untruncated full-text/grep (no vector).
EXHAUSTIVE_TOOL_NAMES: tuple[str, ...] = (
    "full_text_search",
    "grep_search",
    "l0_list",
    "l1_structure",
    "l2_read",
    "l2_list_sections",
)


@beartype
def build_exhaustive_tools(
    backend: SearchBackend, settings: NavSettings | None = None
) -> list[BaseTool]:
    """The exhaustive subagent's tool set: no vector search, with full output."""
    tools = build_search_tools(backend, settings)
    return [item for item in tools if item.name in EXHAUSTIVE_TOOL_NAMES]


__all__ = [
    "EXHAUSTIVE_TOOL_NAMES",
    "MAIN_TOOL_NAMES",
    "MAX_COMPLETE_HITS",
    "MemoryBackend",
    "SearchBackend",
    "SearchHit",
    "SearchResultPage",
    "build_exhaustive_tools",
    "build_search_tools",
]
