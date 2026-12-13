"""The deterministic synthetic corpus generator for Lab 03.

The corpus has >=40 documents, >=200 L2 fragments, several topic folders, exact terms plus
semantic paraphrases plus cross-document links, control facts (including **beyond the first
page** of results), and a finite scope for the full scan.

The generator writes:

- the corpus files themselves to `workspace/data/<topic>/<NN>-<slug>.md`;
- `workspace/manifest.json` — a frozen listing (`document_id`, `path`, `title`, `hash`)
  for reproducibility and as the Lab 04 input;
- `workspace/catalog.json` — a Lab 01-compatible catalog (`CatalogDocument`).

`document_id` is derived deterministically from the relative path
(`anlp_nav.levels.default_document_id`), so a rerun yields the same corpus, the same IDs,
and the same `fragment_id`s — re-ingestion creates no duplicates.

Run (from the `advanced-nlp-labs/` root):

    cd lab03-navigation && uv run python tests/seed_corpus.py
"""

from __future__ import annotations

import json
from pathlib import Path

from anlp_nav.config import CORPUS_ID, NAV_LAB
from anlp_nav.levels import (
    build_corpus_levels,
    validate_levels,
)
from anlp_core.config import settings_for_lab

# --- Corpus description: 5 topics x 8 documents = 40 documents ---

THEMES: tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...] = (
    (
        "storage",
        "Storage",
        (
            ("Replication", "replication"),
            ("Sharding", "sharding"),
            ("Consistency", "consistency"),
            ("Snapshots", "snapshots"),
            ("Compaction", "compaction"),
            ("Caching", "caching"),
            ("Quorum", "quorum"),
            ("Compression", "compression"),
        ),
    ),
    (
        "search",
        "Search",
        (
            ("Inverted index", "inverted-index"),
            ("BM25", "bm25"),
            ("Vector search", "vector-search"),
            ("Hybrid", "hybrid"),
            ("Reranking", "reranking"),
            ("Analyzers", "analyzers"),
            ("Facets", "facets"),
            ("Pagination", "pagination"),
        ),
    ),
    (
        "agents",
        "Agents",
        (
            ("Planning", "planning"),
            ("Memory", "memory"),
            ("Tools", "tools"),
            ("Delegation", "delegation"),
            ("Guardrails", "guardrails"),
            ("Tracing", "tracing"),
            ("Compaction", "compaction"),
            ("Budgets", "budgets"),
        ),
    ),
    (
        "networking",
        "Networking",
        (
            ("Timeouts", "timeouts"),
            ("Retries", "retries"),
            ("Load balancing", "load-balancing"),
            ("Circuit breaker", "circuit-breaker"),
            ("Backpressure", "backpressure"),
            ("Keep-alive", "keep-alive"),
            ("DNS", "dns"),
            ("TLS", "tls"),
        ),
    ),
    (
        "security",
        "Security",
        (
            ("Authentication", "authentication"),
            ("Authorization", "authorization"),
            ("Encryption", "encryption"),
            ("Audit", "audit"),
            ("Isolation", "isolation"),
            ("Secrets", "secrets"),
            ("Rate limit", "rate-limit"),
            ("Injections", "injections"),
        ),
    ),
)

# Control facts: the exact line -> the relative path of the document that contains it.
# Facts in `search/`, `security/`, and `storage/` lie BEYOND the first L0 page at
# `LAB03_PAGE_SIZE=10` (the first 10 documents are `agents/` and the start of `networking/`).
CONTROL_FACTS: tuple[tuple[str, str], ...] = (
    (
        "FACT-CONTROL: replication quorum requires a strict majority of nodes",
        "storage/07-quorum.md",
    ),
    (
        "FACT-CONTROL: hybrid search combines BM25 and vector ranking",
        "search/04-hybrid.md",
    ),
    (
        "FACT-CONTROL: vector search requires the dense_vector dimension to match the embedding model",
        "search/03-vector-search.md",
    ),
    (
        "FACT-CONTROL: rate limit protects the service from resource exhaustion",
        "security/07-rate-limit.md",
    ),
    (
        "FACT-CONTROL: cross-encoder reranking is more expensive in latency",
        "search/05-reranking.md",
    ),
    (
        "FACT-CONTROL: delegating to a subagent preserves a separate context",
        "agents/04-delegation.md",
    ),
    (
        "FACT-CONTROL: a snapshot captures a consistent state of the index",
        "storage/04-snapshots.md",
    ),
    (
        "FACT-CONTROL: pagination limits the response but not the total result",
        "search/08-pagination.md",
    ),
)

# Semantic paraphrases of the same ideas (for vector-search testing).
PARAPHRASES: tuple[str, ...] = (
    "The meaning is close to relevance ranking, but phrased differently.",
    "This statement paraphrases the idea without matching it word for word.",
    "The wording differs, but the topic is the same.",
)


def _relative_document_path(theme_slug: str, index: int, topic_slug: str) -> str:
    """The relative path of a document inside the corpus."""
    return f"{theme_slug}/{index:02d}-{topic_slug}.md"


def _build_document_text(
    theme_title: str,
    topic_title: str,
    index: int,
    fact: str | None,
    related: str,
    related_title: str,
) -> str:
    """Assemble the text of one document with sections, facts, and a cross-reference.

    Each section has 1-2 paragraphs, so a document yields more L2 fragments and the corpus
    comfortably clears the ">=200 fragments" threshold.
    """
    sections: list[tuple[str, list[str]]] = [
        (
            "Overview",
            [
                f"Document {index} of the theme \"{theme_title}\" describes \"{topic_title}\". "
                f"The section introduces the concept and its place in the system.",
                f"Key term of the section: {topic_title.lower()}. "
                f"Next, the mechanism, parameters, and practical examples are covered.",
            ],
        ),
        (
            "Details",
            [
                f"The details cover {topic_title.lower()}: the mechanism, parameters, and "
                f"impact on performance.",
                f"Configuration examples and observations from practice are given. "
                f"{PARAPHRASES[index % len(PARAPHRASES)]}",
            ],
        ),
        (
            "Limitations",
            [
                f"The section lists the limitations of \"{topic_title}\": applicability boundaries, "
                f"impact on latency and cost.",
                "Contested claims that must not be accepted without verification are noted, "
                "along with the conditions under which the approach stops working.",
            ],
        ),
        (
            "Relations",
            [
                f"The topic intersects with the document \"{related_title}\" ({related}).",
                f"Related sections: {theme_title.lower()}, reliability, observability.",
            ],
        ),
    ]
    blocks: list[str] = [f"# {theme_title}: {topic_title}"]
    for heading, paragraphs in sections:
        blocks.append(f"## {heading}")
        for position, paragraph in enumerate(paragraphs):
            blocks.append(paragraph)
            # The control fact becomes its own paragraph in the "Details" section.
            if fact is not None and heading == "Details" and position == 0:
                blocks.append(fact)
    return "\n\n".join(blocks) + "\n"


def _document_plan() -> list[tuple[str, str, str, str, str | None]]:
    """The corpus plan: (relative path, title, category, text, fact)."""
    fact_by_path = {path: fact for fact, path in CONTROL_FACTS}
    flat: list[tuple[str, str, str, str, str | None]] = []
    all_paths: list[tuple[str, str]] = []
    for theme_slug, theme_title, topics in THEMES:
        for index, (topic_title, topic_slug) in enumerate(topics, start=1):
            all_paths.append(
                (_relative_document_path(theme_slug, index, topic_slug), f"{theme_title}: {topic_title}")
            )
    for position, (theme_slug, theme_title, topics) in enumerate(THEMES):
        for index, (topic_title, topic_slug) in enumerate(topics, start=1):
            path = _relative_document_path(theme_slug, index, topic_slug)
            # Cross-reference: the next document around the ring (a cross-document link).
            related_path, related_title = all_paths[(position * 8 + index) % len(all_paths)]
            if related_path == path:
                related_path, related_title = all_paths[(position * 8 + index + 1) % len(all_paths)]
            text = _build_document_text(
                theme_title, topic_title, index, fact_by_path.get(path), related_path, related_title
            )
            flat.append((path, f"{theme_title}: {topic_title}", theme_slug, text, fact_by_path.get(path)))
    return flat


def seed(root: Path) -> dict[str, int]:
    """Create the corpus in `root` (the data folder) and return metrics.

    Returns: documents, L2 fragments, topics, and the number of control facts.
    """
    root.mkdir(parents=True, exist_ok=True)
    plan = _document_plan()
    for relative_path, _title, _category, text, _fact in plan:
        target = root / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    levels = build_corpus_levels(root, CORPUS_ID)
    validate_levels(levels)
    return {
        "documents": len(levels.l0),
        "fragments": len(levels.l2),
        "themes": len(THEMES),
        "control_facts": len(CONTROL_FACTS),
    }


def build_manifest(root: Path) -> list[dict[str, str]]:
    """A frozen corpus listing: document_id/path/title/hash for every document."""
    levels = build_corpus_levels(root, CORPUS_ID)
    return [
        {
            "document_id": doc.document_id,
            "path": doc.path,
            "title": doc.title,
            "hash": doc.content_hash,
        }
        for doc in levels.l0
    ]


def build_catalog(root: Path) -> dict[str, dict[str, str]]:
    """A Lab 01-compatible catalog: document_id -> `CatalogDocument` fields."""
    levels = build_corpus_levels(root, CORPUS_ID)
    catalog: dict[str, dict[str, str]] = {}
    for doc in levels.l0:
        catalog[doc.document_id] = {
            "document_id": doc.document_id,
            "original_path": doc.path,
            "current_path": doc.path,
            "title": doc.title,
            "category": doc.category,
            "content_hash": doc.content_hash,
            "indexing_status": "indexed",
        }
    return catalog


def write_metadata(root: Path, workspace: Path) -> dict[str, int]:
    """Write `manifest.json` and `catalog.json` into `workspace`."""
    workspace.mkdir(parents=True, exist_ok=True)
    manifest = build_manifest(root)
    catalog = build_catalog(root)
    (workspace / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (workspace / "catalog.json").write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {"manifest": len(manifest), "catalog": len(catalog)}


def find_control_facts(root: Path) -> dict[str, str]:
    """Check that every control fact is present in the corpus.

    Returns a "fact -> relative path" map. A missing fact is an error.
    """
    found: dict[str, str] = {}
    for fact, relative_path in CONTROL_FACTS:
        text = (root / relative_path).read_text(encoding="utf-8")
        if fact not in text:
            raise ValueError(f"Control fact not found: {relative_path} :: {fact}")
        found[fact] = relative_path
    return found


if __name__ == "__main__":
    cfg = settings_for_lab(NAV_LAB)
    data_dir = cfg.workspace_root / "data"
    metrics = seed(data_dir)
    metadata = write_metadata(data_dir, cfg.workspace_root)
    facts = find_control_facts(data_dir)
    print(
        f"Corpus created in {data_dir}: {metrics}; "
        f"manifest/catalog: {metadata}; control facts: {len(facts)}"
    )
