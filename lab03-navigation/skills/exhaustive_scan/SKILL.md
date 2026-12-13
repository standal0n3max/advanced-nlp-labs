---
name: exhaustive_scan
description: Full scan of a scope without top-k — visit every document and every L2 fragment, keep a durable coverage registry (covered/uncovered), return partial when the budget runs out, and resume from a cursor.
---

# Skill: full scan without top-k (exhaustive)

This mode's job is **not to find the "top few", but to check everything**. Ranking, vector
filtering, and `k` as a limit on the overall result are forbidden.

## Workflow

1. Fix the **scope** from L0 (a folder or the whole corpus) — it is finite and known.
2. Visit **all** documents in the scope and **all** L2 parts of each document. L1 (summary)
   guides reading but gives **no right to skip** any L2 part.
3. Read full-text/grep with `complete=True` — this is the full result without top-k.
4. Keep a **durable coverage registry**: which documents and fragments are checked. It
   survives a process restart, so the scan can continue.
5. Save every found fact with a source reference
   (`document_id`/`fragment_id`/lines).

## Statuses and resume

- **completed** — only when **all** of the scope is covered (every document and fragment).
- **partial** — the budget ran out early: return the remainder (processed/remaining documents
  and ranges). Progress is not lost.
- **resume** — continues the scan from uncovered fragments **without resetting** coverage.

## Control

- The trace must contain no `vector_search` and no ranked top-k.
- Coverage statistics **do not replace** full pagination: the scan is proven by visiting all
  parts, not by a summary.
