# Lab 04 — Temporal: auto-ingest and topic reports

On top of Labs 01–03 (`anlp-core → anlp-agent → anlp-harness → anlp-nav`), the lab adds
**two** automations with Temporal, without building a new ReAct loop, scheduler, or
queue:

- **Task 1 — auto-ingest:** the detector notices completed new files in
  [`workspace/input/`](workspace/input) and **itself** starts a Temporal Workflow that calls the
  Lab 03 ingestion agent (`anlp_nav.ingest.run_ingestion`);
- **Task 2 — periodic topic reports:** a Temporal Schedule starts a topic-analysis
  Workflow; at startup it freezes the list of documents from L0, reads L1/L2 through the
  harness, and publishes a **separate report document to L0**
  (`workspace/data/_reports/topics_<period>.md` + index `anlp_l0_reports` +
  [`_reports/index.json`](workspace/data/_reports/index.json)).

The package is `anlp-temporal`, the lab folder is `lab04-temporal/`, the shared library is
[`common/anlp_core`](../common/anlp_core).

![Lab 04 automation: detector → Workflow → ingest; Schedule → topic report](../docs/diagrams/lab04.svg)

*Contract — input: new files in [`workspace/input/`](workspace/input) and a per-topic schedule; the Labs 01–03
system underneath. Output: an always-fresh knowledge base (auto-ingest) and scheduled topic
reports published to a separate `anlp_l0_reports` index. Two Temporal chains: the detector
starts `IngestWorkflow` (Task 1), and the Schedule starts `TopicReportWorkflow` (Task 2).
Idempotency is held by Temporal policies and durable keys.*

---

## 1. Requirements

- macOS/Linux, Python **3.11**, [uv](https://docs.astral.sh/uv/).
- **Temporal CLI** (local dev-server) — required for Task 1/2.
- An OpenRouter key with access to a chat model and an embedding model (real runs).
- **Docker + Elasticsearch** — L0/L1/L2 and the report live in ES.

The Temporal CLI provides a local dev-server (in-memory + Web UI at `http://localhost:8233`):

```bash
brew install temporal                                   # macOS
# or, without brew: curl -sSf https://temporal.download/cli.sh | sh
temporal server start-dev                                # gRPC :7233, Web UI :8233
# fallback without the CLI: docker run --rm -p 7233:7233 -p 8233:8233 temporalio/auto-setup:latest
```

---

## 2. Install and preparation

All commands are run from the root of `advanced-nlp-labs/`.

```bash
cp .env.example .env          # fill in OPENROUTER_API_KEY
uv sync --all-packages
```

Lab 04-specific `.env` variables (see [`.env.example`](../.env.example)): `TEMPORAL_ADDRESS`,
`TEMPORAL_NAMESPACE`, `TEMPORAL_TASK_QUEUE`, `TEMPORAL_INGEST_INTERVAL_SECONDS`,
`TEMPORAL_STABILITY_SECONDS`, `TEMPORAL_REPORT_INTERVAL_SECONDS`,
`TEMPORAL_SCHEDULE_ID`, `TEMPORAL_ACTIVITY_MAX_ATTEMPTS`,
`TEMPORAL_HEARTBEAT_SECONDS`, `LAB04_INDEX_REPORTS`, `LAB04_REPORTS_DIR`,
`LAB04_FAIL_ANALYZE_ONCE`. Secrets are not committed. All settings are taken through
`settings_for_lab("lab04-temporal")`, so `skills_dir`/`traces_dir`/`runtime_dir` point to the
Lab 04 folder.

---

## 3. New-file detector

The deterministic core of Task 1, running **outside** Temporal. Algorithm:

1. periodic recursive scan of [`workspace/input/`](workspace/input) (only `.md`/`.txt`);
2. **stability check** — size and mtime unchanged for
   `TEMPORAL_STABILITY_SECONDS` (files `.tmp`/`.part`/`~`/hidden are skipped —
   the temp-rename heuristic);
3. assembly of a batch of new stable files and a **deterministic** `batch_id`
   (SHA-1 of the sorted set of relative paths);
4. **read** of the durable key `StateStore.has_operation("ingest:<batch_id>")` —
   an already processed batch is skipped.

**The detector does not set durable keys.** The `ingest:<batch_id>` key is set by the
**Activity after** a successful write of L0/L1/L2, so a Workflow crash cannot lose the file.
The keys live in SQLite (`runtime/lab04-temporal/task_state.sqlite`), so after a crash the
detector again sees unprocessed files and starts ingestion anew.

```bash
uv run anlp-temporal detect-once                 # one pass (for tests/demo)
uv run anlp-temporal detect-watch                # loop (Ctrl+C to exit)
uv run anlp-temporal detect-watch --interval 2   # custom scan interval
```

Example `detect-once` output:

```json
{
  "batch": {"batch_id": "f6ebc92314d8a7a1", "folder": "input",
            "files": ["note.md", "sub/other.txt"]},
  "stable": ["note.md", "sub/other.txt"],
  "unstable": [],
  "skipped": ["half.md.part"],
  "already_processed": false,
  "action": "start ingest"
}
```

---

## 4. Auto-ingest Workflow (Task 1)

Task 1 in full is the chain "detector → Temporal Workflow → Activity → Lab 03 ingestion":

```
detect.py (scan + stability + read of the durable key)
  → client.start_ingest(id="ingest-<batch_id>", USE_EXISTING + REJECT_DUPLICATE)
    → IngestWorkflow (workflows.py, only temporalio + contracts)
      → ingest_activity (activities.py, all I/O)
        → anlp_nav.ingest.run_ingestion (Lab 03) → L0/L1/L2 in ES
        → catalog.json: indexed/error
        → durable key ingest:<batch_id> (after success)
```

- **[`workflows.py`](anlp_temporal/workflows.py)** — `IngestWorkflow`: calls the Activity **by name string**
  (`INGEST_ACTIVITY_NAME`) so as not to import [`activities.py`](anlp_temporal/activities.py) into the sandbox. The
  Activity policy (`maximum_attempts`, `heartbeat_seconds`, `start_to_close_seconds`)
  arrives in `IngestRequest.policy` (the Workflow is deterministic and does not read the
  environment).
- **[`activities.py`](anlp_temporal/activities.py)** — `ingest_activity`: resolves the folder (`safe_path`), **organizes**
  files `input → data` (name conflict → suffix `-N`), runs Lab 03's `run_ingestion`
  (path **relative** to the workspace) with `settings=settings_for_lab("lab04-temporal")`
  and `thread_id=f"ingest:{batch_id}"`, registers the files in [`catalog.json`](workspace/catalog.json) with status
  `indexed`/`error`, **at the end** sets the durable key `ingest:<batch_id>`,
  and periodically sends `activity.heartbeat()`.
- **[`worker.py`](anlp_temporal/worker.py)** — `Worker(task_queue=…, workflows=[IngestWorkflow],
  activities=[ingest_activity], activity_executor=ThreadPoolExecutor(...),
  max_concurrent_activities=1–2)` (the limit avoids a lock on the shared SQLite).
- **[`client.py`](anlp_temporal/client.py)** — `connect_temporal` (pydantic converter) and `start_ingest`:
  `id=f"ingest-<batch_id>"`, `id_conflict_policy=USE_EXISTING`,
  `id_reuse_policy=REJECT_DUPLICATE`.

### Idempotency

Two levels: the **Temporal ID** (a repeated signal while a run is running reuses it via
`USE_EXISTING`; a new start after a closed successful run is rejected via `REJECT_DUPLICATE`)
and the **durable key** `ingest:<batch_id>` in `StateStore`, set by the Activity after a
successful write. A closed **failed** run is not replayed, so the key is not set and the
detector's rescan picks the batch up again.

### CLI

```bash
uv run anlp-temporal worker                        # Worker until Ctrl+C
uv run anlp-temporal start-ingest --folder workspace/input   # manual start (demo)
```

### Data contracts

[`anlp_temporal/contracts.py`](anlp_temporal/contracts.py) — pydantic models of the Workflow input/output, **sandbox-safe**
(they import only `pydantic`; no `langchain`/`elasticsearch`/`anlp_*`), because both
[`workflows.py`](anlp_temporal/workflows.py) in the Temporal sandbox and [`activities.py`](anlp_temporal/activities.py) read them:

- `IngestRequest` = `{folder, batch_id, policy}`;
  `ActivityPolicy` = `{maximum_attempts, heartbeat_seconds, start_to_close_seconds}`;
  `IngestSummary` = `{documents, fragments, batch_id, status}`;
- `ReportRef` = `{report_id, path, period, documents_covered, documents_total, status}`
  (the report text is in the file, not in Temporal history).

Durable keys: `ingest:<batch_id>` (Task 1), `report:<period>` (Task 2) — the helpers
`ingest_batch_key` / `report_period_key`. `STATE_TASK_ID = "lab04-temporal"` — the shared
`task_id`: the detector reads the key, the Activity sets it with the same `task_id`.

---

## 5. Schedule and topic reports (Task 2)

Task 2 is the chain "Temporal Schedule → topic-analysis Workflow → report publication to L0":

```
Schedule (schedules.py, interval, overlap=SKIP)
  → TopicReportWorkflow (workflows.py, only temporalio + contracts)
      period = request.period or workflow.now()  (deterministic fallback)
    → freeze_scope_activity  (reports.py: list of document_id from L0 anlp_l0)
    → analyze_activity       (Lab 03 main agent in the Lab 02 harness; draft → file)
    → publish_report_activity (reports.py: file + anlp_l0_reports + _reports/index.json)
        → durable key report:<period> (after successful publication)
```

- **[`reports.py`](anlp_temporal/reports.py)** — `freeze_scope()` (freezes `document_id` from L0 via Lab 03's
  `elastic_backend`), `publish_report(...)` (file
  `workspace/data/_reports/topics_<period>.md`, upsert into `anlp_l0_reports` by
  `report_id = sha1(period)`, update of [`_reports/index.json`](workspace/data/_reports/index.json) with history and `latest`),
  `reports_list()` / `reports_open()`.
- **[`bootstrap_es.py`](anlp_temporal/bootstrap_es.py)** — mapping of `anlp_l0_reports` via `anlp_core.es.ensure_index`
  (idempotent; no vectors — the report opens by `report_id`). The report lives in a separate
  index (**not** `anlp_l0`), so it never becomes analysis input; ingestion excludes [`_reports/`](workspace/data/_reports).
- **[`prompt.py`](anlp_temporal/prompt.py)** — the system prompt for a **corpus-level cross-document review**: walk L1
  of all documents in scope, merge related topics, confirm against L2
  (`document_id`/`fragment_id`), mark unread/`partial`, block `DATA_SAFETY`.
- **[`activities.py`](anlp_temporal/activities.py)** — `freeze_scope_activity`, `analyze_activity` (assembles the Lab 03
  `NavStack` + `build_main_agent` inside the Lab 02 `build_harness`,
  `settings=settings_for_lab("lab04-temporal")`, `thread_id=f"report:{period}"`,
  periodic `activity.heartbeat()`, writes a markdown draft to a file and returns a light
  `ReportDraft`), `publish_report_activity` (sets the durable key after publication).
- **[`workflows.py`](anlp_temporal/workflows.py)** — `TopicReportWorkflow`: `period` is an input argument; with an empty
  period — a deterministic `workflow.now().strftime("%Y-%m-%dT%H:%M")`. Imports — only
  `temporalio` + `contracts`.
- **Coverage — from the trace (`coverage_from_trace`).** Compaction collapses earlier messages,
  so coverage is taken from the `tool_result` events of the run's JSONL trace, which records
  every tool result.
- **[`schedules.py`](anlp_temporal/schedules.py)** — `create_schedule(TEMPORAL_SCHEDULE_ID, Schedule(...))`,
  `ScheduleSpec(intervals=[ScheduleIntervalSpec(every=...)])`,
  `SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP)`; `list_schedules`, `trigger_schedule`,
  `pause_schedule`, `stop_schedule`.

The report is published idempotently: `report_id = sha1(period)` is the record `_id` and the key
in [`_reports/index.json`](workspace/data/_reports/index.json) (a repeat overwrites the same record), and the durable key
`report:<period>` is set after a successful write of the file + index + `index.json`.

### CLI

```bash
uv run python -m anlp_temporal.bootstrap_es            # create anlp_l0_reports
uv run anlp-temporal schedule-create --interval 60     # report schedule
uv run anlp-temporal schedule-trigger                  # immediate run (demo)
uv run anlp-temporal schedule-list                     # id, interval, pause
uv run anlp-temporal reports                           # registry _reports/index.json
uv run anlp-temporal reports-open <report_id>          # report markdown
uv run anlp-temporal status                            # reports + schedules
uv run anlp-temporal schedule-pause && uv run anlp-temporal schedule-stop
```

---

## 6. Tests and traces

```bash
uv sync --all-packages
uv run pytest lab04-temporal -q     # 112 passed
uv run mypy --strict common lab01-agent lab02-harness lab03-navigation lab04-temporal
uv run pyright
```

Deterministic tests (no LLM and no network) cover the detector (filtering, the stability
window, `batch_id` determinism, dedup by durable key, rescan-on-restart), the Activity
(`input → data`, `safe_path`, idempotent catalog registration, the durable key set only after
success, heartbeat), the Workflow/Client/Worker on a real local dev-server (success, retries,
`USE_EXISTING`/`REJECT_DUPLICATE` dedup), the end-to-end ingestion path with Lab 03's real
`ingest_folder` (fake ES), report publication (file + index + registry, idempotency by
`report_id`, `reports_list`/`reports_open`), the Schedule lifecycle, and sandbox-safety
(`contracts`/`workflows` do not import `langchain`/`elasticsearch`/`anlp_*`).

The test package is named `lab04_tests` (a unique name avoids a `Duplicate module named
"tests"` collision with Lab 03 under the shared `mypy_path`).

Traces are in [`traces/`](traces) (JSONL from `anlp_core.trace.Tracer`:
`message`/`tool_call`/`tool_result`/`context_estimate`/`usage_reconciled`; no secrets).

---

## 7. Real runs

The runs below were performed on a dev-server, Worker + Elasticsearch (`docker compose`) +
OpenRouter (`baai/bge-m3`, dim 1024).

### 7.1 Data

The base corpus is generated deterministically by [`seed_lab04_corpus.py`](seed_lab04_corpus.py): **12 documents**
in 4 topics ([`agents`](workspace/data/agents), [`reliability`](workspace/data/reliability), [`search`](workspace/data/search), [`storage`](workspace/data/storage)), compatible with Lab 03's
`seed_corpus.py` (`build_corpus_levels`), so `document_id`/`fragment_id` are deterministic.
[`workspace/input/`](workspace/input) starts with 2 files for auto-ingest and new-topic files for the
growth periods. The final corpus is **16 documents / 122 fragments**: the 12 base documents plus
`agent-delegation.md` and `inverted-index.md` (first batch), `tracing.md` (new `observability` theme,
second batch) and `caching.md` (third batch). [`workspace/manifest.json`](workspace/manifest.json) and
[`workspace/catalog.json`](workspace/catalog.json) are regenerated over that final corpus, so
`document_id`/`fragment_id` match Elasticsearch; the `_reports/` folder is excluded from the analysis
input (the additive `exclude_dirs`).

### 7.2 Auto-ingest (Task 1)

```
detect-watch → start_ingest → IngestWorkflow → ingest_activity → run_ingestion (Lab 03)
```

| Batch | Files | Result | Traces |
|---|---|---|---|
| `9b859389e0a83fd8` | 14 (base corpus + 2) | `{documents:14, fragments:109}` | `ingest-9b859389e0a83fd8-….jsonl` |
| `b9181175cf4fa5ff` | 1 (`tracing.md`) | `{documents:15, fragments:117}` | `ingest-b9181175cf4fa5ff-….jsonl` |
| `810a2cfd36e1752e` | 1 (`caching.md`) | `{documents:16, fragments:122}` | `ingest-810a2cfd36e1752e-….jsonl` |

The `detect-watch` detector **itself** starts `IngestWorkflow` for a stable batch
(`action: "ingest"`) — no manual command is needed. All three Workflows are `COMPLETED` with
`Activity attempts = 1`.

### 7.3 Reports (Task 2)

| Period | Result | File |
|---|---|---|
| `2026-12-13T08:21` | 15/15, `completed` | [`_reports/topics_2026-12-13T08:21.md`](workspace/data/_reports/topics_2026-12-13T08:21.md) |
| `2026-12-13T08:26` | 15/15, `completed` (Worker restart) | [`_reports/topics_2026-12-13T08:26.md`](workspace/data/_reports/topics_2026-12-13T08:26.md) |
| `2026-12-13T08:35` | **16/16**, `completed` | [`_reports/topics_2026-12-13T08:35.md`](workspace/data/_reports/topics_2026-12-13T08:35.md) |
| `2026-12-13T08:38` | **16/16**, `completed` (fail-once retry) | [`_reports/topics_2026-12-13T08:38.md`](workspace/data/_reports/topics_2026-12-13T08:38.md) |

Each run produces **exactly one** report (a markdown file + a record in `anlp_l0_reports` +
a record in [`_reports/index.json`](workspace/data/_reports/index.json)); reports open "from L0" via
`uv run anlp-temporal reports-open <report_id>`. A Worker restart in the middle of one run
(`2026-12-13T08:26`) was recovered from the saved harness task (`thread_id=f"report:<period>"`,
`AsyncSqliteSaver`) and published the report **once** — two traces of the same period
(`report-2026-12-13T08:26-ee10f4c6….jsonl`, 19 tool calls, the killed Worker;
`report-2026-12-13T08:26-282e9578….jsonl`, 44 tool calls, the resuming Worker) record the
interruption and the continuation. The `LAB04_FAIL_ANALYZE_ONCE` hook (`2026-12-13T08:38`)
gives one failed `analyze_activity` attempt and a retry, still without a duplicate: the durable
key `analyze-fail:<period>` fires once, `report:<period>` is set only after the successful
publication, and `_reports/index.json` holds a single `08:38` record.

---

## 8. Structure

```
advanced-nlp-labs/
├── common/anlp_core/          # config, llm, paths, schemas, trace, es, mcp, skills, agent
└── lab04-temporal/
    ├── anlp_temporal/
    │   ├── contracts.py       # sandbox-safe pydantic contracts
    │   ├── detect.py          # new-file detector (scan + stability + durable key)
    │   ├── workflows.py       # IngestWorkflow, TopicReportWorkflow
    │   ├── activities.py      # ingest / freeze_scope / analyze / publish_report
    │   ├── reports.py         # freeze_scope + publish_report + registry
    │   ├── schedules.py       # Temporal Schedule lifecycle
    │   ├── client.py          # connect + start_ingest
    │   ├── worker.py          # Worker
    │   ├── bootstrap_es.py    # anlp_l0_reports mapping
    │   ├── prompt.py          # topic-review prompt
    │   └── cli.py             # CLI
    ├── seed_lab04_corpus.py   # deterministic corpus + manifest/catalog
    ├── workspace/{input,data}/, manifest.json, catalog.json, data/_reports/
    ├── lab04_tests/           # deterministic tests (no LLM/network)
    └── traces/*.jsonl
```

## 9. Limitations

- Labs 01–03 are not changed beyond the additive `exclude_dirs` in
  `iter_corpus_files`/`build_corpus_levels`/`ingest_folder`/`run_ingestion`.
- `anlp_l0_reports` is created via `bootstrap_es` (idempotently); for a clean run the index
  is deleted (`curl -X DELETE`), since `ensure_index` does not touch an existing one.
- The files `_reports/draft_<period>.md` are analysis drafts (large text outside Temporal
  history); after publication they match `topics_<period>.md` and serve as an artifact.
- dev-server in-memory: history is lost on stop — to demonstrate the Worker restart the
  server was not stopped; the Schedule is recreated after a clean start.
- Repeated real runs spawn `*-N.md` copies in the corpus and append records of the catalog —
  before the final state, clean `workspace/data`, `catalog.json`, `runtime/`,
  `traces/` and delete the Lab 04 documents from ES by `document_id`.

---

## 10. Before submission

- [x] Runs from the README from scratch (`uv sync` → `docker compose` → `seed_lab04_corpus.py`
      → Temporal dev-server → Worker → CLI).
- [x] Real Temporal Service and Worker; all I/O and LLM calls happen only in Activities
      (the Workflow stays deterministic).
- [x] Auto-ingest (Task 1): new files are detected and ingested without a manual command.
- [x] Schedule (Task 2): ≥2 runs produce separate reports on L0 (`anlp_l0_reports`).
- [x] Report artifacts are excluded from the analysis input (no self-feeding loop).
- [x] Idempotent publication via `report_id`/the durable key (no duplicate reports).
- [x] Retries, overlap, and Worker restart handled without losses or duplicates.
- [x] Failure/limit → `partial` report without a duplicate.
- [x] Scenario traces (8) and deterministic tests (112) green.
- [x] `mypy --strict` and `pyright --strict` with no errors; no secrets in traces.
- [x] Lab output (`_reports/*`, `index.json`) is documented and reproducible.
