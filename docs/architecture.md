# `advanced-nlp-labs` architecture

A monorepo of four sequential "Agent Systems Engineering" labs. Flat directories
`lab01-agent … lab04-temporal` plus a shared foundation [`common/anlp_core`](../common/anlp_core).

## Package layers and dependencies

```mermaid
flowchart TD
    subgraph Common[common/anlp_core — lab-agnostic]
        Config[config: Settings + settings_for_lab]
        LLM[llm: build_chat_model + build_embeddings]
        Paths[paths: safe_path]
        Schemas[schemas: CatalogDocument/Excerpt]
        Trace[trace: Tracer + TraceMiddleware]
        ES[es: es_client + ensure_index]
        MCP[mcp: MCP connections]
        Skills[skills: loader over skills_dirs]
        Agent[agent: build_agent + default_middleware]
    end
    subgraph L1[lab01-agent: anlp-agent]
        Organizer["build_organizer_agent"]
        T8[8 file tools]
        Cat[catalog]
    end
    subgraph L2[lab02-harness: anlp-harness]
        Harness[budgets/compaction/limits/artifacts/web/state]
    end
    subgraph L3[lab03-navigation: anlp-nav]
        Nav["L0/L1/L2 (levels, index, es_backend)"]
        Search6["6 search tools (L1/L2 × full-text/grep/vector)"]
        Agents3["main + deep/exhaustive (blocking delegation)"]
        Exh["exhaustive: registry + scanner (no top-k)"]
        Ingest3["ingest (deterministic + agentic)"]
    end
    subgraph L4[lab04-temporal: anlp-temporal]
        Temporal[workflows: IngestWorkflow, TopicReportWorkflow]
        Sched[schedules: interval + overlap=SKIP]
        Detect[detect: input scan + stability + durable keys]
        Acts[activities: ingest / freeze_scope / analyze / publish_report]
        Reports[reports: anlp_l0_reports + _reports/index.json]
    end
    Common --> L1 --> L2 --> L3 --> L4
```

Dependencies are strictly linear: `anlp-core` → `anlp-agent` → `anlp-harness` →
`anlp-nav` → `anlp-temporal`. Each lab is self-contained for submission (its own
README/CLI/tests/traces) and reuses the previous one through public entry points.

## Temporal automation (Lab 04)

Lab 04 builds no new ReAct loop, scheduler or queue: Temporal only **coordinates**, and all
I/O runs in Activities.

| Flow | Chain |
|---|---|
| Task 1 (auto-ingest) | [`detect.py`](../lab04-temporal/anlp_temporal/detect.py) (scan `input` + stability + read durable key) → `client.start_ingest(id="ingest-<batch>", USE_EXISTING + REJECT_DUPLICATE)` → `IngestWorkflow` → `ingest_activity` → `anlp_nav.ingest.run_ingestion` (Lab 03) → L0/L1/L2 + ES |
| Task 2 (reports) | `Schedule` (interval, `overlap=SKIP`) → `TopicReportWorkflow` → `freeze_scope_activity` (scope from `anlp_l0`) → `analyze_activity` (Lab 03 agent inside the Lab 02 harness) → `publish_report_activity` (file + `anlp_l0_reports` + [`_reports/index.json`](../lab04-temporal/workspace/data/_reports/index.json)) |

Boundaries: [`workflows.py`](../lab04-temporal/anlp_temporal/workflows.py) imports only `temporalio` + [`contracts.py`](../lab04-temporal/anlp_temporal/contracts.py) (sandbox);
`langchain`/`elasticsearch`/`anlp_*` appear only in [`activities.py`](../lab04-temporal/anlp_temporal/activities.py). Only IDs and
lightweight pydantic contracts travel through Temporal history; large texts live in
files/artifacts. Idempotency is two-level: the Temporal ID
(`USE_EXISTING`/`REJECT_DUPLICATE`) plus durable keys
`ingest:<batch_id>`/`report:<period>` in `StateStore` (set in the Activity **after** a
successful write).

## Navigational levels (Lab 03)

| Level | ES index | Contents | Key |
|---|---|---|---|
| L0 | `anlp_l0` | corpus catalog (path/title/category/hash) | `document_id` |
| L1 | `anlp_l1` | summary + structure (sections → L2), `dense_vector` | `document_id` |
| L2 | `anlp_l2` | exact text fragments, `dense_vector` | `fragment_id` |

Navigation follows IDs strictly: **L0 → L1 → L2**; L1 points the way but never replaces L2.
`fragment_id = sha1(document_id + content_hash + start_line + end_line)` — the same stable
key as `excerpt_id` in Lab 01. Embeddings come from `anlp_core.llm.build_embeddings`
(`baai/bge-m3`, 1024; the dimension must match `LAB03_EMBEDDING_DIM`).

## Public reuse points

| Package | Entry point | Used by |
|---|---|---|
| `anlp-core` | `config.settings_for_lab`, `llm.build_chat_model`/`build_embeddings`, `es.ensure_index`, `mcp.load_mcp_tools`, `skills.*`, `agent.build_agent` | all labs |
| `anlp-agent` | `anlp_agent.agent.build_organizer_agent` | Lab 02, Lab 03 |
| `anlp-harness` | `anlp_harness.harness.*` (harness assembly, checkpoints), `anlp_harness.state.StateStore` (durable keys) | Lab 03, Lab 04 |
| `anlp-nav` | `anlp_nav.agents.*`, `anlp_nav.ingest.ingest_folder`/`run_ingestion`, `anlp_nav.es_backend.elastic_backend`, `anlp_nav.search_tools.build_search_tools`, `anlp_nav.levels.*` | Lab 04 |
| `anlp-agent` | `anlp_agent.catalog.Catalog` (status `indexed`/`error`) | Lab 04 |

## Configuration

`Settings.lab_root` (env `ANLP_LAB_ROOT`) sets the lab folder; `workspace_root`, `skills_dir`
and `traces_dir` derive from it; `runtime_dir = runtime/<lab>`. `settings_for_lab("<folder-name>")`
caches settings per lab.

## Freeze points (stable public contracts)

- Signatures of `anlp_core.agent.build_agent` and `anlp_agent.agent.build_organizer_agent`.
- The `CatalogDocument` / `Excerpt` contracts (see [data-contracts.md](data-contracts.md)).
- The `settings_for_lab(lab_name)` schema and `Settings.lab_root`.
- The linear package dependency chain.
