"""Restore the original Lab 01 test-data set.

Creates `workspace/input/` (13 files, ≥3 topics, an empty and an ambiguous document,
two same-named readmes) and `workspace/incoming/` (two files to add during a
session). Used to make the runs reproducible.

Run: uv run python tests/seed_workspace.py
"""

from __future__ import annotations

from anlp_core.config import get_settings

FILES: dict[str, str] = {
    "input/search_basics.md": (
        "# Search basics\n\n"
        "Full-text search matches a user query against document content.\n"
        "Key concepts: inverted index, tokenization, stemming, ranking.\n\n"
        "The inverted index stores a mapping from term -> list of documents and positions.\n"
        "It is the core of any search engine: Elasticsearch, Lucene, Solr.\n\n"
        "BM25 ranking accounts for term frequency, document length, and saturation.\n"
        "The higher the score, the more relevant the document is to the query.\n"
    ),
    "input/search_ranking.md": (
        "# Ranking results\n\n"
        "BM25 is the default probabilistic ranking model in Elasticsearch.\n"
        "It beats TF-IDF on short and long documents thanks to frequency saturation.\n\n"
        "Ranking factors: term frequency, inverse document frequency, field length.\n"
        "Tuning similarity lets you switch the model to TF-IDF or DFR.\n"
    ),
    "input/indexes_elastic.md": (
        "# Indexes in Elasticsearch\n\n"
        "An index is a logical store of documents, split into shards.\n"
        "Mapping defines field types: text is analyzed, keyword is stored as is.\n\n"
        "Use keyword for exact search by identifiers.\n"
        "Use text with an analyzer for full-text search.\n"
        "An alias lets you switch physical indexes without changing the client.\n"
    ),
    "input/indexes_mapping.md": (
        "# Mapping and analyzers\n\n"
        "An analyzer consists of character filters, a tokenizer, and token filters.\n"
        "The standard analyzer splits text on whitespace and lowercases it.\n\n"
        "An explicit mapping prevents the dynamic creation of wrong field types.\n"
        "The indexed_at field has type date, excerpt_id is keyword for exact matching.\n"
    ),
    "input/projects/project_alpha.md": (
        "# Project Alpha\n\n"
        "Goal: build a search service over internal documentation.\n"
        "Stack: Elasticsearch 8, Python, FastAPI.\n\n"
        "Stages: document collection, indexing, search, ranking, feedback.\n"
        "Owner: the search team. Deadline: end of the quarter.\n"
    ),
    "input/projects/project_beta.md": (
        "# Project Beta\n\n"
        "Goal: a recommendation system based on query history.\n"
        "It uses vector representations of documents and queries.\n\n"
        "Metrics: recall@10, MRR, catalog coverage.\n"
        "Integration with the Alpha search service through a shared index.\n"
    ),
    "input/courses/nlp_intro.md": (
        "# Introduction to NLP\n\n"
        "Natural language processing studies methods of text analysis.\n"
        "Basic tasks: classification, NER, machine translation, question answering.\n\n"
        "Tokenization is the first step of the pipeline. Embeddings represent words as vectors.\n"
        "Transformers dominate modern NLP systems.\n"
    ),
    "input/courses/nlp_embeddings.md": (
        "# Embeddings\n\n"
        "An embedding is a dense vector of fixed dimension that encodes the meaning of text.\n"
        "Fragments close in meaning have close vectors (cosine similarity).\n\n"
        "Vector search complements lexical search: it finds matches by meaning, not by words.\n"
        "Hybrid search combines BM25 and vector ranking.\n"
    ),
    "input/meeting_notes.md": (
        "# Meeting notes\n\n"
        "We discussed the plan for indexing documents in Elasticsearch.\n"
        "We decided to start with lexical search and add vector search later.\n\n"
        "Tasks: set up the mapping, choose an analyzer, define excerpts.\n"
        "The next meeting is in a week.\n"
    ),
    "input/ambiguous_mixed.md": (
        "# A note about search and the project\n\n"
        "This document concerns both search and projects at the same time.\n"
        "On one hand, it describes indexes and ranking.\n"
        "On the other, the plan of project Gamma and its stages.\n\n"
        "An ambiguous example for testing classification.\n"
    ),
    "input/projects/readme.md": (
        "# Projects README\n\n"
        "A list of active projects and their brief descriptions.\n"
        "Alpha — search, Beta — recommendations, Gamma — analytics.\n"
    ),
    "input/courses/readme.md": (
        "# Courses README\n\n"
        "Learning materials on NLP and search systems.\n"
        "The intro course and the embeddings course.\n"
    ),
    "incoming/vector_search.md": (
        "# Vector search\n\n"
        "Vector search finds documents nearest in meaning in the embedding space.\n"
        "It uses the ANN algorithm HNSW for fast approximate search.\n\n"
        "The similarity metric is cosine or Euclidean. The HNSW index stores a neighbor graph.\n"
    ),
    "incoming/ops_runbook.md": (
        "# Operations runbook\n\n"
        "Cluster health check: GET _cluster/health, the status must be green or yellow.\n"
        "Node restart: stop, wait for shard reallocation, start.\n\n"
        "Monitoring: watch the number of pending tasks and unassigned shards.\n"
    ),
}


def seed() -> None:
    """Create the source files and the empty marker file."""
    root = get_settings().workspace_root
    for rel, content in FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    (root / "input" / "empty_note.md").write_text("", encoding="utf-8")
    print(f"Source data created in {root}")


if __name__ == "__main__":
    seed()
