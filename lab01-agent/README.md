# Lab 01 — Agent: LangGraph, ReAct, tools, MCP, and skills

Conversational CLI assistant for organizing local documents. It reads
[`workspace/input/`](workspace/input), proposes a structure, and moves files into [`workspace/data/`](workspace/data),
maintains a service catalog, and on request writes excerpts with metadata into
**Elasticsearch via MCP**. The lab's output (catalog + excerpt index) is the
foundation for Lab 03 (Hybrid navigational search).

The implementation is part of the `advanced-nlp-labs/` monorepo (shared library
[`common/anlp_core`](../common/anlp_core), lab folder `lab01-agent/`).

![Lab 01 agent graph: ReAct, 8 tools, MCP, skills](../docs/diagrams/lab01.svg)

*Contract — input: a user request and the files in [`workspace/input/`](workspace/input). Output: organized files
in [`workspace/data/`](workspace/data), [`catalog.json`](workspace/catalog.json), and an `anlp_excerpts` index. ReAct loop
(`build_organizer_agent`) with eight file tools, Elasticsearch MCP tools, and lazy skills;
history lives in `SqliteSaver`. This catalog and excerpt index are the foundation for Lab 03.*

---

## 1. What is implemented

| Component | Where |
|---|---|
| Prebuilt ReAct (`create_agent`), system prompt, CLI history, graph understanding | [`anlp_agent/agent.py`](anlp_agent/agent.py), [`prompt.py`](anlp_agent/prompt.py), [`cli.py`](anlp_agent/cli.py) |
| Eight typed tools, organization and moves | [`anlp_agent/tools.py`](anlp_agent/tools.py) |
| Elasticsearch via MCP: write + search, metadata, deduplication | [`anlp_core/mcp.py`](../common/anlp_core/mcp.py), [`bootstrap_es.py`](anlp_agent/bootstrap_es.py) |
| Two skills with lazy loading | [`anlp_core/skills.py`](../common/anlp_core/skills.py), `skills/*/SKILL.md` |
| Catalog for navigation, checks, reproducibility | [`anlp_agent/catalog.py`](anlp_agent/catalog.py), [`workspace/catalog.json`](workspace/catalog.json) |

Additionally: deterministic catalog and excerpt-preparation tools
(`catalog_*`, `file_hash`, `excerpt_key`, `read_lines`) — so that `document_id`
is not derived from the path, and `excerpt_id` is stable and deduplicable.

---

## 2. Requirements

- macOS/Linux, Python **3.11**, [uv](https://docs.astral.sh/uv/).
- Docker (for Elasticsearch 8.x).
- Go 1.21+ — only for installing the MCP server (the `mcp-elasticsearch` binary).
- An OpenRouter key with access to `deepseek/deepseek-v4.1-flash`.

---

## 3. Setup and preparation

All commands run from the root of `advanced-nlp-labs/`.

### 3.1 Environment

```bash
cp .env.example .env          # fill in OPENROUTER_API_KEY
uv sync --all-packages
```

The `.env` file (see [`.env.example`](../.env.example)) sets: `OPENROUTER_API_KEY`, `LLM_MODEL`,
`LLM_BASE_URL`, `ES_URL`, `ES_INDEX_EXCERPTS`, `MCP_ES_COMMAND`,
`MCP_ES_ADDRESSES`, `MCP_ES_VERSION`, and the tool limits. Secrets are not committed.

### 3.2 Elasticsearch and the MCP server

```bash
docker compose up -d
curl -s http://localhost:9200/_cluster/health   # expect status green/yellow
uv run python -m anlp_agent.bootstrap_es        # creates the anlp_excerpts index with a mapping
go install github.com/AeaZer/mcp-elasticsearch@latest   # v1.0.0 -> ~/go/bin/mcp-elasticsearch
```

`bootstrap_es` is idempotent: a repeated run does not change an existing index. The MCP server
[AeaZer/mcp-elasticsearch](https://github.com/AeaZer/mcp-elasticsearch) (Go, stdio, ES 7–9) exposes
12 tools; the lab uses `es_document_index` (upsert by a stable `id`), `es_search`,
`es_document_update`, and `es_bulk`. Indexing is an upsert by `excerpt_id`, so re-indexing an
unchanged file creates no duplicate; after a `move`, `current_path` is updated in ES and the catalog.
If the MCP server does not come up, the agent is still assembled and file organization continues
(the system prompt forbids marking indexing as successful in that case). Make sure `~/go/bin` is in
`PATH`; configuration is via env (`ES_ADDRESSES`, `ES_VERSION`, `MCP_PROTOCOL=stdio`).

Mapping of the `anlp_excerpts` index: `excerpt_id` (keyword), `document_id` (keyword),
`current_path` (keyword), `title` (text), `category` (keyword), `text` (text),
`start_line` (int), `end_line` (int), `content_hash` (keyword), `indexed_at` (date).

### 3.3 Test data

[`workspace/input/`](workspace/input) contains 13 files (≥3 topics: search/indexes, projects,
courses), including the empty [`empty_note.md`](workspace/input/empty_note.md), the ambiguous `ambiguous_mixed.md`, and two
same-named `readme.md` in different subfolders. Two files to add during the session
live in [`workspace/incoming/`](workspace/incoming) (`vector_search.md`, `ops_runbook.md`).

Restore the original set (if a run changed it):

```bash
cd lab01-agent
uv run python tests/seed_workspace.py
```

[`workspace/data/`](workspace/data) and [`workspace/catalog.json`](workspace/catalog.json) in the repository are the **result
of a recorded demo run** (see the traces). The original [`workspace/input/`](workspace/input) is the starting
state; to reproduce the organization from scratch, restore input with the script
above, clear [`data/`](workspace/data) and [`catalog.json`](workspace/catalog.json), and run the scenario (section 8).

---

## 4. Running the CLI

```bash
cd lab01-agent
uv run python -m anlp_agent.cli --thread demo chat
```

| Command | Purpose |
|---|---|
| `ask "text"` | a single request |
| `chat` | interactive dialogue (`/exit` to quit) |
| `state` | current graph state |
| `history` | checkpoint history |
| `graph` | graph diagram (mermaid) |

Useful flags: `--thread ID` (history by ID), `--label NAME` (trace name),
`--no-mcp` (without MCP, for debugging), `--no-trace` (without the JSONL trace).
History is stored in `runtime/agent.sqlite` (`AsyncSqliteSaver`), so context
survives between process runs; traces are in [`traces/`](traces).

Example dialogue:

```
you> Look at the input folder. Organize the documents by topic in data.
agent> [load_skill(organize_files)] [ls(input)] [read(...)] [move(...)] [catalog_upsert(...)]
       Moved 12 files into data/{search,indexes,courses,projects,meetings,misc}.
       The empty empty_note.md was left with status empty.

you> Put excerpts from three documents about search into Elastic.
agent> [load_skill(index_excerpts)] [catalog_list] [read_lines] [excerpt_key]
       [es_document_index(id=excerpt_id)] [es_search] [catalog_set_status(indexed)]
       3 excerpts written, search confirms the write.

you> What do we have about BM25 ranking? Open the source.
agent> [es_search("BM25")] -> data/search/search_ranking.md (lines 3–5)
       [read(data/search/search_ranking.md)] ...

you> I added two new files. Process only the new ones.
agent> [ls(input)] -> vector_search.md, ops_runbook.md
       Moved into data/search and data/ops, registered in the catalog.
```

---

## 5. Agent graph (prebuilt ReAct)

`create_agent` from LangChain (built on LangGraph) — no custom loop is written.
The actual graph (`uv run python -m anlp_agent.cli graph`):

```mermaid
graph TD;
    __start__([__start__]):::first
    model(model)
    tools(tools)
    ToolCallLimitMiddleware\2eafter_model(ToolCallLimitMiddleware.after_model)
    ModelCallLimitMiddleware\2ebefore_model(ModelCallLimitMiddleware.before_model)
    ModelCallLimitMiddleware\2eafter_model(ModelCallLimitMiddleware.after_model)
    __end__([__end__]):::last
    ModelCallLimitMiddleware\2eafter_model --> ToolCallLimitMiddleware\2eafter_model;
    ModelCallLimitMiddleware\2ebefore_model -.-> __end__;
    ModelCallLimitMiddleware\2ebefore_model -.-> model;
    ToolCallLimitMiddleware\2eafter_model -.-> ModelCallLimitMiddleware\2ebefore_model;
    ToolCallLimitMiddleware\2eafter_model -.-> __end__;
    ToolCallLimitMiddleware\2eafter_model -.-> tools;
    __start__ --> ModelCallLimitMiddleware\2ebefore_model;
    model --> ModelCallLimitMiddleware\2eafter_model;
    tools -.-> ModelCallLimitMiddleware\2ebefore_model;
```

How it works: the **model node** receives the history and the tool list and, if needed, returns an
`AIMessage` with `tool_calls`; conditional routing sends that to the **tool node**, which executes
the calls and appends `ToolMessage`s with matching `tool_call_id`. Control returns to the model,
which either calls the next tool or answers; the `add_messages` reducer preserves tool call/result
pairs, and termination happens when the model answers without `tool_calls`. The limits
(`ModelCallLimitMiddleware`, `ToolCallLimitMiddleware`) stop a looping case. The trace
`traces/02-index-*.jsonl` shows the real sequence model → tools → model → … → end.

---

## 6. The eight tools ([`anlp_agent/tools.py`](anlp_agent/tools.py))

| Tool | Arguments | Behavior |
|---|---|---|
| `read` (cat/read) | `path` | file text, path, truncation flag |
| `head` | `path, n` | first n lines (n > 0) |
| `tail` | `path, n` | last n lines in the original order; empty file → empty |
| `grep` | `pattern, path, recursive, max_matches` | literal substring; path, 1-based line, text; limit and remainder |
| `ls` | `path` | one level: name, type, size; stable order |
| `write` | `path, content, mode` | UTF-8 overwrite/append, creates parent folders |
| `move` | `source, destination` | move; does not silently overwrite; returns the old/new path or a conflict |
| `web_fetch` | `url` | timeout and size limit; original/final URL, status, text, truncation |

All paths are confined to [`workspace/`](workspace) via `anlp_core.paths.safe_path` (normalization,
`resolve()`, containment, rejection of `../` and symlink escapes). Every tool
returns consistent JSON success/error, and errors (invalid `n`, missing
file, name conflict, HTTP error, timeout) become the agent's observations.

---

## 7. Data contracts and skills

### Catalog [`workspace/catalog.json`](workspace/catalog.json)

```json
{
  "<document_id>": {
    "document_id": "uuid4-hex",
    "original_path": "input/notes/search.md",
    "current_path": "data/search/notes.md",
    "title": "Search notes",
    "category": "search",
    "content_hash": "sha256 of the content",
    "indexing_status": "indexed | pending | error | empty"
  }
}
```

- `document_id` — a UUID, not derived from the path, survives a `move`.
- `content_hash` — SHA-256 of the content (not the name/path); preserved on a move.

### Excerpt in the `anlp_excerpts` index

`excerpt_id`, `document_id`, `current_path`, `title`, `category`, `text`,
`start_line`, `end_line`, `content_hash`, `indexed_at`.

- `excerpt_id = sha1(document_id + content_hash + start_line + end_line)` —
  a stable key for a line range within a document version (deduplication).
- Relationship: `excerpt.document_id → catalog.document_id`; `current_path` gives the
  location; line ranges are 1-based inclusive.
- Empty files remain in the catalog with status `empty` and are not indexed.

Export of the current index records: [`workspace/excerpts_export.json`](workspace/excerpts_export.json).

### Skills

Two folders in [`skills/`](skills) with `SKILL.md`: [`organize_files`](skills/organize_files) (inspection, structure,
ambiguity, moves, catalog) and [`index_excerpts`](skills/index_excerpts) (choosing excerpts, metadata, writing to ES,
verifying with search, syncing paths after a move). The system prompt holds only metadata
(name + description); the full text is loaded by the `load_skill(name)` tool on demand.

---

## 8. Tests and traces

```bash
cd lab01-agent
uv run pytest tests/ -q          # 28 tests (tools, catalog, graph)
cd ..
uv run mypy common lab01-agent   # Success: no issues found
uv run pyright                   # 0 errors (strict)
```

Deterministic tests cover the contracts of all eight tools (including `web_fetch`
success/HTTP error/timeout and path safety), the catalog (UUID/hash survive a move, empty file,
broken JSON), `excerpt_id` deduplication, lazy skill loading, and the graph on a fake LLM
(model → tools → model, history preservation, loop termination by the call limit). End-to-end
scenarios require ES + MCP + OpenRouter:

```bash
printf '%s\n' 'Look at the input folder and organize the documents by topic in data' \
  | uv run python tests/scenario_run.py demo
```

Scenario traces in [`traces/`](traces) (format `{ts, run_id, kind, ...}`; secrets excluded):

| File | Scenario |
|---|---|
| `traces/01-organize-*.jsonl` | initial organization of 12 files into 5 topics |
| `traces/02-index-*.jsonl` | writing excerpts of 3 documents via MCP + search |
| `traces/03-repeat-move-search-*.jsonl` | re-indexing (dedup), move + path sync, search |
| `traces/04-newfiles-browse-*.jsonl` | two new files in a session, repeated `ls`, folder browsing |
| `traces/05-errors-*.jsonl` | `../`, `/etc/passwd`, missing file, name conflict |
| `traces/06-cli-*.jsonl` | CLI `ask` with history preservation |
| `traces/07-mcp-down-*.jsonl` | unavailable MCP: organization continues, indexing not marked successful |

---

## 9. Structure

```
advanced-nlp-labs/
├── common/anlp_core/        # config, llm(+embeddings), paths, schemas, trace,
│                            # es, mcp, skills, agent (shared skeleton, lab-agnostic)
└── lab01-agent/
    ├── anlp_agent/
    │   ├── agent.py         # build_organizer_agent (on top of anlp_core.agent)
    │   ├── tools.py         # 8 tools
    │   ├── catalog.py       # UUID, hash, catalog.json + catalog tools
    │   ├── bootstrap_es.py  # mapping of the anlp_excerpts index (wrapper over anlp_core.es)
    │   ├── prompt.py        # system instruction
    │   └── cli.py           # async CLI (ask/chat/state/history/graph)
    ├── skills/{organize_files,index_excerpts}/SKILL.md
    ├── workspace/{input,incoming,data}/, catalog.json, excerpts_export.json
    ├── tests/               # test_tools, test_catalog, test_graph, scenario_run, seed_workspace
    └── traces/*.jsonl
```

Shared infrastructure ([`common/anlp_core/`](../common/anlp_core)): `config` (lab-agnostic paths via
`lab_root`), `llm` (`build_chat_model` + `build_embeddings`), `paths`, `schemas`,
`trace`, `es` (client + index creation), `mcp` (MCP connections), `skills`
(lazy loading from a list of directories), `agent` (`build_agent` + `TraceMiddleware`).
Labs 02-04 reuse these modules and `build_organizer_agent`.

## 10. Limitations

- A single local single-node Elasticsearch; authentication disabled
  (`xpack.security.enabled=false`) — for the learning environment only.
- The CLI is asynchronous (MCP tools are asynchronous); background file watchers
  are not implemented — new files are discovered by a repeated `ls` on request.
- Re-indexing a changed file creates new excerpts for new ranges;
  deleting old versions is not implemented (the spec does not require it).
- `deepseek/deepseek-v4.1-flash` via OpenRouter: when the provider is overloaded,
  retries are possible — `max_retries` and execution limits account for this.
- PDF/OCR/images and large documents are outside the lab's scope.

---

## 11. Before submission

- [x] Runs from the README from scratch (uv sync → docker compose → bootstrap_es → MCP → CLI).
- [x] Prebuilt ReAct (`create_agent`), system prompt, CLI history, graph
      diagram and explanation (section 5).
- [x] Eight typed tools, real moves input → data and
      data → data.
- [x] New files during a session are processed by a repeated `ls`.
- [x] Writing and searching via MCP (not a direct ES call), ≥3 documents indexed.
- [x] Two skills with lazy loading.
- [x] The catalog and excerpts reference existing files; dedup confirmed;
      `document_id`/hash survive a move; the path is synced in ES and the catalog.
- [x] Test data, traces of each scenario, index export.
- [x] `mypy --strict` and `pyright --strict` with no errors.
- [x] The `web_fetch` timeout is covered by a test (the `/slow` endpoint), looping
      is stopped by the model call limit, an unavailable MCP does not break the agent
      (tests + trace `07-mcp-down-*.jsonl`).
