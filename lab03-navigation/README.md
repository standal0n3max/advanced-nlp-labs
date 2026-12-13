# Lab 03 — Hybrid navigational search (L0/L1/L2)

Navigational search on top of the organizer (Lab 01) and the harness (Lab 02). The ingestion
agent organizes the corpus and builds three levels in Elasticsearch; the main agent answers
questions, **delegates** hard tasks to a deep subagent, and runs an **exhaustive** sweep
without top-k. No custom ReAct loop is written — everything is assembled through
`build_organizer_agent` (Lab 01) and `build_harness` (Lab 02).

The implementation is part of the `advanced-nlp-labs/` monorepo (shared library
`common/anlp_core`, lab folder `lab03-navigation/`, package `anlp-nav`).

![Lab 03 navigation: main agent + deep/exhaustive + L0/L1/L2](../docs/diagrams/lab03.svg)

*The main agent answers on its own, delegates to a deep subagent, or runs an exhaustive sweep;
search proceeds through levels L0 (catalog) → L1 (summaries) → L2 (source fragments).*

---

## 1. What is implemented

| Component | Where | Spec points |
|---|---|---|
| Agentic ingestion on top of Lab 1–2, CLI with a folder of new files, no duplicates | `anlp_nav/ingest.py`, `cli.py` (`ingest --folder`, `--agentic`) | 20 |
| Own L0/L1/L2 organization and navigation by ID | `anlp_nav/schemas.py`, `levels.py`, `es_backend.py` | 20 |
| 6 search tools (L1/L2 × full-text/grep/vector) + navigation | `anlp_nav/search_tools.py`, `es_backend.py` | 20 |
| Main agent, blocking delegation, deep search | `anlp_nav/agents.py`, `prompt.py` | 20 |
| Exhaustive without top-k, durable coverage registry, partial/resume | `anlp_nav/exhaustive.py`, `registry.py` | 15 |
| README, corpus, reproducibility, traces | `README.md`, `workspace/`, `traces/` | 5 |

Additionally: three skills with lazy loading (`navigational_search`,
`exhaustive_scan`, `ingest_corpus`), the CLI `ask/chat/coverage/state/history/graph/
pause/resume/cancel/limits`, and traces of real runs.

---

## 2. Requirements

- macOS/Linux, Python **3.11**, [uv](https://docs.astral.sh/uv/).
- An OpenRouter key with access to the chat model `deepseek/deepseek-v4.1-flash` and to an
  embedding model (for real runs).
- **Docker + Elasticsearch** (required: L0/L1/L2 live in ES).

---

## 3. Installation and setup

All commands run from the root of `advanced-nlp-labs/`.

### 3.1 Environment

```bash
cp .env.example .env          # fill in OPENROUTER_API_KEY
uv sync --all-packages
```

Lab 03-specific `.env` variables (see `.env.example`): `EMBEDDING_MODEL`,
`LAB03_INDEX_L0/L1/L2`, `LAB03_EMBEDDING_DIM`, `LAB03_PAGE_SIZE`,
`LAB03_SCOPE_MAX_DOCUMENTS/FRAGMENTS/CHARS`. Secrets are not committed.

> **Embedding model.** By default the code uses `baai/bge-m3` (**1024** dimensions) — this
> model is available from the `deepinfra` provider. If your OpenRouter account allows only
> `deepinfra`, `openai/text-embedding-3-small` (1536) returns `404 No allowed providers`.
> The `LAB03_EMBEDDING_DIM` dimension **must** match the model: on a mismatch ingestion fails
> with a clear error (`LAB03_EMBEDDING_DIM` in the message) before writing to ES.

### 3.2 Elasticsearch

```bash
docker compose up -d
curl -s http://localhost:9200/_cluster/health    # green/yellow
```

### 3.3 Corpus

```bash
cd lab03-navigation
uv run python tests/seed_corpus.py
cd ..
```

Creates `workspace/data/` and `workspace/manifest.json` + `workspace/catalog.json`:

- **40 documents**, **328 L2 fragments**, **5 topic folders** of 8 documents each
  (`agents/`, `networking/`, `search/`, `security/`, `storage/`);
- **8 control facts** `FACT-CONTROL:` — one per document numbered `04`, `07`, `08` in each
  topic (for example `storage/07-quorum.md`, `agents/04-delegation.md`), including facts that
  lie **beyond the first page** of results;
- cross-document links in the "Links" section (for example `storage/08-compression.md` →
  `search/01-inverted-index.md`), which makes the corpus a connected graph;
- `manifest.json` (frozen: `document_id`/`path`/`title`/`hash`) and a Lab 01-compatible
  `catalog.json`.

### 3.4 Indices and ingestion

```bash
uv run python -m anlp_nav.bootstrap_es                     # L0/L1/L2 indices (+ dense_vector)
uv run anlp-nav ingest --folder workspace/data             # deterministic + embeddings
# or offline (fast, without vector search):
uv run anlp-nav ingest --folder workspace/data --no-embeddings
```

**Agentic ingestion** (the LLM itself organizes the folder of new files and builds the levels):

```bash
uv run anlp-nav ingest --folder workspace/incoming --agentic
```

The agent inspects the folder, reads the documents, picks a topic, and moves the files into
`workspace/data/<topic>/`, registers them in the catalog, and writes excerpts. Then
deterministic code builds L0/L1/L2 and writes them to ES **idempotently** (repeating unchanged
inputs creates no duplicates — stable `document_id`/`fragment_id`).

---

## 4. Running the CLI

```bash
cd lab03-navigation
uv run python -m anlp_nav.cli --task-id demo --thread demo chat
```

Global flags (`--thread`, `--task-id`, `--label`, `--no-trace`) go **before** the subcommand.

| Command | Purpose |
|---|---|
| `ask "text"` | a single request to the main agent |
| `chat` | interactive dialogue (`/exit` to quit) |
| `ingest --folder <folder> [--agentic] [--no-embeddings]` | corpus ingestion |
| `bootstrap-es` | create the L0/L1/L2 indices (idempotent) |
| `nav <document_id>` | the L1 structure and L2 sections of a document |
| `search <l1\|l2> <full-text\|grep\|vector> <query>` | one of the 6 search combinations |
| `coverage` | exhaustive sweep coverage (covered/uncovered) from the durable registry |
| `status` / `state` / `history` | budget, task state, history |
| `pause` / `resume` / `cancel` | task control |
| `limits --steps 120` | raise the limit **without** resetting accumulated spend |
| `graph` | graph diagram (mermaid) |

State: `runtime/lab03-navigation/{coverage,budgets,task_state}.sqlite`,
`agent.sqlite` (checkpoints), artifacts — `runtime/lab03-navigation/artifacts/`.
Everything survives a process restart.

### Dialogue example

```
you> What is replication quorum across the corpus?
agent> FACT-CONTROL: replication quorum requires a strict majority of nodes
       — storage/07-quorum.md, line 13 (document_id f721388e…, fragment_id a9e5d372…).
       For the rest (formulas, node counts, behavior during a network partition)
       there is not enough evidence — the corpus does not contain it.

you> On what line is this written and in which document? Give the fragment_id.
agent> Document storage/07-quorum.md, line 13, fragment_id a9e5d372… (context preserved).
```

Simple questions go directly through L1/L2. The main agent delegates hard ones ("compare",
"break into subquestions") to `delegate_deep`; a full sweep goes to `delegate_exhaustive`.

---

## 5. L0/L1/L2 levels and ES schemas

| Level | Index | What it stores | Key |
|---|---|---|---|
| **L0** | `anlp_l0` | corpus catalog: `corpus_id`, `path`, `title`, `document_id`, `content_hash`, `category`, `l1_pointer` | `document_id` |
| **L1** | `anlp_l1` | `document_id`, `title`, `summary`, `structure` (sections with line ranges and pointers to L2), `category`, `content_hash`, `embedding` | `document_id` |
| **L2** | `anlp_l2` | `fragment_id`, `document_id`, `section_id`, `path`, `start_line`, `end_line`, `text`, `position`, `content_hash`, `embedding` | `fragment_id` |

- **Navigation strictly by ID: L0 → L1 → L2.** L1 (summary/structure) guides reading
  but **does not replace** L2 evidence.
- `fragment_id = sha1(document_id + content_hash + start_line + end_line)` — the same
  stable key as `excerpt_id` in Lab 01; repeated ingestion creates no duplicate.
- `dense_vector`: `dims=1024`, `similarity=cosine`, `index=true` (HNSW).

---

## 6. Tools by agent

**6 search combinations** (input — `level` L1/L2 + optional `scope`):

| Tool | L1 | L2 |
|---|---|---|
| `full_text_search` | `match` on `summary` | `match` on `text` (BM25) |
| `grep_search` | substring in structure/summary | substring in text, **exact lines** (no ranking) |
| `vector_search` | kNN on the summary embedding | kNN on the fragment embedding |

Navigation: `l0_list` (pagination/`complete=True`), `l1_structure(document_id)`,
`l2_read(fragment_id, radius)` (+ neighbors), `l2_list_sections(document_id)`.

| Agent | Tools |
|---|---|
| **main** | Lab 01 organizer/catalog + Lab 02 (`read_range`/`read_page`/`web_*`) + 6 searches + navigation + `delegate_deep`/`delegate_exhaustive` |
| **deep** | 6 searches + navigation (own prompt/context) |
| **exhaustive** | navigation + `full_text`/`grep` with `complete=True` (no top-k/vector) + `exhaustive_scan` |

---

## 7. Delegation (blocking)

`delegate_deep` and `delegate_exhaustive` take a **natural-language task**
(plus `scope`/`corpus_id`/`parent_task_id`/budget metadata), run a nested
agent in a **separate context** (its own `thread_id`, prompt, and tool set), and
return a structured result:

```json
{"status": "completed", "conclusions": "...", "evidence_refs": [...],
 "open_questions": [], "usage": {...},
 "covered": [...], "uncovered": [], "coverage": {...}}
```

The subagent's budget is charged to the **parent task's budget** (a shared `BudgetLedger`).

> **Nonblocking call — not applicable.** The spec recommends nonblocking delegation but
> allows blocking. Here the **blocking** variant is chosen: main waits for the subagent,
> and the harness sets the boundaries (steps/tokens/depth). DeepAgents/nonblocking are not
> used.

---

## 8. Exhaustive without top-k, coverage, and resume

- **Scope** is fixed from L0 (a folder or the whole corpus) and is finite.
- **All** documents and **all** L2 parts are traversed; L1 guides but gives no right to
  skip L2. Full-text/grep are read in `complete=True` mode — without top-k and without
  vector filtering.
- The **durable coverage registry** (`registry.py`, SQLite, WAL): documents/fragments with
  `pending`/`covered` statuses; survives a restart.
- On budget exhaustion — **`partial`** with the remainder (processed/remaining);
  `resume` continues from uncovered units, **without resetting** coverage;
  **`completed`** — only after the whole scope has been checked.
- The CLI `coverage` shows covered/uncovered from the registry.

---

## 9. Guardrails, budgets, artifacts

Inherited from Lab 02 unchanged: the task root (`workspace/`, `safe_path`),
the output limit (`OutputGuard` → artifacts + `read_artifact`), budgets
(`reserve`/`reconcile`, `limits` without reset), compaction (`before_model`),
cancel/deadline, checkpoints (`AsyncSqliteSaver`). The subagent's spend counts toward the
parent's budget. Skills load lazily (Lab 01 + its own).

---

## 10. Tests and verification

```bash
uv run pytest lab03-navigation -q                              # 78 passed
uv run mypy --strict common lab01-agent lab02-harness lab03-navigation
uv run pyright
uv run pytest -q                                               # full regression: 220 passed
```

Deterministic tests (the fake LLMs `ScriptedModel`/`DispatchModel`, a fake ES)
cover: building L0/L1/L2 and validating IDs/positions; the 6 combinations; ingestion
dedup; delegation (task text + separate context); exhaustive (full traversal, coverage,
partial/resume, absence of top-k); the root/budget/output boundaries; the CLI.

---

## 11. Traces of real runs

`traces/*.jsonl` (JSONL, one event per line: `message`/`tool_call`/`tool_result`/
`usage_reconciled`/`context_estimate`/`compaction`). There are no secrets in the traces.

| File | Scenario |
|---|---|
| `qa1-ask-*.jsonl`, `qa1-followup-*.jsonl` | a simple question + follow-up (context preserved across processes) |
| `six-*.jsonl` | all 6 search combinations (one call of each) |
| `deep-*.jsonl` | deep delegation: task text, separate context, ≥2 rounds |
| `exh-*.jsonl` | exhaustive complete: traversal of the `storage` folder, all mentions of quorum |
| `resume-*.jsonl` | exhaustive partial (10/65) → `resume` → completed (65/65) |

The `exh-*.jsonl` trace has **no** `vector_search`/top-k — that is the proof of a full
sweep. In `deep-*.jsonl` you can see the `delegate_deep` call with a natural-language
task and the subagent's subsequent navigation rounds.

---

## 12. Limitations

- **Blocking delegation** (nonblocking — not applicable, see §7).
- The corpus is synthetic and deliberately "template-like": some documents share fragment
  `content_hash` values, so dedup/relevance metrics on it are conditional.
- `grep` confirms a substring in the code on top of the ES selection; for very long
  fragments the snippet is truncated, so confirmation runs over the truncated text.
- Vector search requires an embedding model available to your OpenRouter provider
  (see §3.1).
- The lab's output (L0/L1/L2, `manifest.json`, the ingestion CLI) is reused in Lab 04.
