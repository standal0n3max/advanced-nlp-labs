---
name: index_excerpts
description: Choose meaningful excerpts, build metadata, write to Elasticsearch through MCP, verify by search, and sync paths after moves.
---

# Skill: index_excerpts

## When to use
When the user asks to "put a file into Elastic", index a folder or the whole collection, find
something in Elasticsearch, or open a source from a hit.

## Procedure

1. **Choose excerpts.** Read the document (`read`/`head`). Select fragments that carry meaning:
   definitions, key statements, instructions. An excerpt is an EXACT piece of the source text
   with line references (1-based, inclusive). For a small file, the excerpt can be the whole
   text.
2. **Metadata.** For each excerpt build the fields:
   `excerpt_id`, `document_id`, `current_path`, `title`, `category`, `text`,
   `start_line`, `end_line`, `content_hash`, `indexed_at`.
3. **Stable key.** `excerpt_id = sha1(document_id + content_hash + start_line + end_line)`.
   Re-indexing an unchanged file uses the same keys and creates NO duplicates.
4. **Write through MCP.** Call `es_document_index(index="anlp_excerpts", id=excerpt_id,
   body=<excerpt fields>)`. This is an upsert by `id=excerpt_id`.
5. **Verify by search.** Call `es_search` by `document_id` or text and make sure the excerpts
   are found and their `current_path` and lines are correct.
6. **Sync after move.** If the document was moved, find all its excerpts (`es_search` by
   `document_id`) and update `current_path` through `es_document_update`/`es_bulk`. Update the
   catalog too.
7. **Empty files.** Do not index empty excerpts; keep status `empty` in the catalog.
8. **MCP/ES errors.** If a write fails, report the error and mark `indexing_status=pending`
   (or `error`) in the catalog so it can be retried later. File organization can continue.

## Rules
- An excerpt must be verifiable against the source lines and the content hash.
- `document_id` is not derived from the path; it survives a move.
- Write/search only through the Elasticsearch MCP tools.
