---
name: navigational_search
description: Navigational corpus search L0→L1→L2 — pick a document from the catalog, read structure/summary, read exact fragments, and use the 6 search combinations (full-text/grep/vector × L1/L2).
---

# Skill: navigational search L0 → L1 → L2

The corpus is stored in three levels. **Read by level, do not skip ahead**:

- **L0** — the corpus catalog: `document_id`, path, title, category. Tool `l0_list`
  (pagination: `page`/`cursor`, `complete=True` for the whole listing).
- **L1** — a document's summary and structure: sections with line ranges and pointers to L2.
  Tool `l1_structure(document_id)`; sections with fragments — `l2_list_sections(document_id)`.
- **L2** — exact text fragments: `fragment_id`, `document_id`, `section_id`, `path`,
  `start_line`/`end_line`, `position`. Tool `l2_read(fragment_id, radius)` (fragment plus
  neighbors).

## Workflow

1. Determine the scope (folder/document) — from the user's question or through `l0_list`.
2. Find candidates with one of the **6 combinations** (level × mode):
   - **full-text** (`full_text_search`) — ranked word search;
   - **grep** (`grep_search`) — literal substring, exact lines (no ranking);
   - **vector** (`vector_search`) — semantic kNN (needs embeddings).
   Each mode runs on `l1` (summary/titles) and `l2` (fragment text).
3. Move from a candidate to **L2**: `l2_read(fragment_id)` — read the exact text and its
   neighbors.
4. Support the answer with an L2 reference: `document_id`/`fragment_id` and the line range.

## Control

- **L1 (summary) guides but is not evidence.** Never pass a summary off as a direct L2 quote —
  confirm it by reading the fragment.
- **grep is not ranked search.** A substring is confirmed in code, and results come back by
  path and line, not by relevance.
- **Pagination:** `page_size` limits **one response**, not the overall result; to read
  everything, follow `next_cursor` (or use `complete=True`).
- If there is no support — say so: "not enough evidence".
