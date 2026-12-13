# Caching

## Overview

Caching stores the results of expensive computations closer to the consumer, so that a
repeated request does not recompute the data. In agent systems, LLM answers, tool results
and embeddings are cached.

## Details

- **TTL** sets the lifetime of an entry: once it expires, the entry is considered stale.
- **Invalidation** removes an entry when the source changes; without it the cache serves
  stale data.
- **Miss** and **hit** are the basic cache-efficiency metrics.
- **Eviction** (LRU/LFU) frees space when the cache is full.

## Limitations

The cache is not a source of truth: it speeds up reads but does not replace storage.
Incorrect invalidation is more dangerous than no cache — it yields a silently stale answer.

## Relations

The topic intersects with the document "Storage: Consistency" (storage/03-consistency.md).

FACT-CONTROL: a cache entry with an expired TTL must not be used for an answer.
