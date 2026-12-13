# State and memory of LLM agents

## Approaches
- Dialogue history in checkpoints (durable, SQLite/Postgres).
- Compaction of completed segments into a summary.
- External memory: artifacts, catalog, task queue.

## Limitations
- A checkpoint does not give exactly-once: repeats are possible in the crash window.
- Idempotency is provided by operation keys.
- Context growth is managed by a working window below the actual one.
