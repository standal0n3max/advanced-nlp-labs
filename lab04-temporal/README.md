# Lab 04 — Temporal: auto-ingest and topic reports

On top of Labs 01–03 (`anlp-core → anlp-agent → anlp-harness → anlp-nav`), the lab adds
**two** automations with Temporal, without building a new ReAct loop, scheduler, or
queue:

- **Task 1 — auto-ingest:** the detector notices completed new files in
  `workspace/input/` and **itself** starts a Temporal Workflow that calls the
  Lab 03 ingestion agent (`anlp_nav.ingest.run_ingestion`);
- **Task 2 — periodic topic reports:** a Temporal Schedule starts a topic-analysis
  Workflow; at startup it freezes the list of documents from L0, reads L1/L2 through the
  harness, and publishes a **separate report document to L0**
  (`workspace/data/_reports/topics_<period>.md` + index `anlp_l0_reports` +
  `_reports/index.json`).

The package is `anlp-temporal`, the lab folder is `lab04-temporal/`, the shared library is
`common/anlp_core`. Implementation proceeds in runs (see "Implementation status").

![Lab 04 automation: detector → Workflow → ingest; Schedule → topic report](../docs/diagrams/lab04.svg)

*Two Temporal chains: the detector starts `IngestWorkflow` (Task 1), and the Schedule —
`TopicReportWorkflow` (Task 2). Idempotency is held by Temporal policies and durable keys.*

---

## 1. Requirements

- macOS/Linux, Python **3.11**, [uv](https://docs.astral.sh/uv/).
- **Temporal CLI** (local dev-server) — required for Task 1/2.
- An OpenRouter key with access to a chat model and an embedding model (real runs).
- **Docker + Elasticsearch** — L0/L1/L2 and the report live in ES.

### 1.1 Installing the Temporal CLI

The CLI provides a local dev-server (in-memory + Web UI at `http://localhost:8233`).

```bash
# macOS (Homebrew)
brew install temporal

# Linux/macOS without brew — binary from temporal.io
curl -sSf https://temporal.download/cli.sh | sh
export PATH="$HOME/.temporalio/bin:$PATH"   # add to ~/.zshrc
```

Check:

```bash
temporal --version
```

### 1.2 Starting the dev-server

```bash
temporal server start-dev          # gRPC :7233, Web UI :8233
```

The flags are useful for a clean run: `temporal server start-dev --db-filename temporal.db`
(history survives a restart; by default in-memory loses history).

### 1.3 Fallback without the CLI (Docker)

If you cannot install the CLI, bring up the same dev-server in a container:

```bash
docker run --rm -p 7233:7233 -p 8233:8233 temporalio/auto-setup:latest
```

The ports match the defaults of `TEMPORAL_ADDRESS=localhost:7233`. The project's
`docker-compose.yml` does **not** change.

---

## 2. Install and preparation

All commands are run from the root of `advanced-nlp-labs/`.

```bash
cp .env.example .env          # fill in OPENROUTER_API_KEY
uv sync --all-packages
```

Lab 04-specific `.env` variables (see `.env.example`): `TEMPORAL_ADDRESS`,
`TEMPORAL_NAMESPACE`, `TEMPORAL_TASK_QUEUE`, `TEMPORAL_INGEST_INTERVAL_SECONDS`,
`TEMPORAL_STABILITY_SECONDS`, `TEMPORAL_REPORT_INTERVAL_SECONDS`,
`TEMPORAL_SCHEDULE_ID`, `TEMPORAL_ACTIVITY_MAX_ATTEMPTS`,
`TEMPORAL_HEARTBEAT_SECONDS`, `LAB04_INDEX_REPORTS`, `LAB04_REPORTS_DIR`,
`LAB04_FAIL_ANALYZE_ONCE`. Secrets are not committed.

> **Path isolation.** All settings are taken through
> `settings_for_lab("lab04-temporal")` (a `TemporalSettings` composition), so
> `skills_dir`/`traces_dir`/`runtime_dir` point to the Lab 04 folder, not Lab 01
> (the Lab 02 pitfall).

---

## 3. Implementation status

| Run | Content | Status |
|---|---|---|
| **1** | Package skeleton (M0) + new-file detector (M1) | **done** |
| **2** | Task 1: `IngestWorkflow` + `ingest_activity` + Worker/Client (M2) | **done** |
| **3** | Task 2: `TopicReportWorkflow` + Schedule + reports (M3) | **done** |
| **4** | Real runs, traces, data, README (M4) | **done** |

The real M4 runs were performed on a dev-server (Temporal CLI from the SDK cache) + Worker +
Elasticsearch + OpenRouter (`baai/bge-m3`, dim 1024): auto-ingest of 3 batches, 5 topic
reports, a Worker restart in the middle of analysis, failure/retry without a duplicate, and
corpus growth. The full report is in §8.

---

## 4. New-file detector (M1)

The deterministic core of Task 1, running **outside** Temporal. Algorithm:

1. periodic recursive scan of `workspace/input/` (only `.md`/`.txt`);
2. **stability check** — size and mtime unchanged for
   `TEMPORAL_STABILITY_SECONDS` (files `.tmp`/`.part`/`~`/hidden are skipped —
   the temp-rename heuristic);
3. assembly of a batch of new stable files and a **deterministic** `batch_id`
   (SHA-1 of the sorted set of relative paths);
4. **read** of the durable key `StateStore.has_operation("ingest:<batch_id>")` —
   an already processed batch is skipped.

**The detector does not set durable keys.** The `ingest:<batch_id>` key is set by the
**Activity after** a successful write of L0/L1/L2 (M2). Otherwise a Workflow crash would
lose the file: the detector would consider the batch processed although ingestion did not
finish (spec:523 "No lost files").

**Rescan-on-restart:** keys and observations do not live only in memory. The keys live in
SQLite (`runtime/lab04-temporal/task_state.sqlite`), so after a crash the detector again
sees unprocessed files (no key yet) and starts ingestion anew. If the key is set, a
repeated run is skipped.

### CLI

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

## 5. Auto-ingest Workflow (M2, Task 1)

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

- **`workflows.py`** — `IngestWorkflow`: calls the Activity **by name string**
  (`INGEST_ACTIVITY_NAME`) so as not to import `activities.py` into the sandbox. The
  Activity policy (`maximum_attempts`, `heartbeat_seconds`, `start_to_close_seconds`)
  arrives in `IngestRequest.policy` (the Workflow is deterministic and does not read the
  environment).
- **`activities.py`** — `ingest_activity`: resolves the folder (`safe_path`), **organizes**
  files `input → data` (name conflict → suffix `-N`), runs Lab 03's `run_ingestion`
  (path **relative** to the workspace) with `settings=settings_for_lab("lab04-temporal")`
  and `thread_id=f"ingest:{batch_id}"`, registers the files in `catalog.json` with status
  `indexed`/`error` (spec:493), **at the end** sets the durable key `ingest:<batch_id>`,
  and periodically sends `activity.heartbeat()`. The heavy ingestion runner is replaceable
  via `set_ingest_runner` (tests — without LLM/ES).
- **`worker.py`** — `Worker(task_queue=…, workflows=[IngestWorkflow],
  activities=[ingest_activity], activity_executor=ThreadPoolExecutor(...),
  max_concurrent_activities=1–2)`. The concurrency limit — the shared SQLite
  (checkpointer/`StateStore`) hits a lock (the Lab 02/03 pitfall).
- **`client.py`** — `connect_temporal` (pydantic converter) and `start_ingest`:
  `id=f"ingest-<batch_id>"`, `id_conflict_policy=USE_EXISTING`,
  `id_reuse_policy=REJECT_DUPLICATE`.

### Two-level idempotency

1. **Temporal ID** (primary dedup): a repeated signal while a run is *running* reuses
   it (`USE_EXISTING`); after a *closed successful* run a new start is rejected
   (`REJECT_DUPLICATE`) — there will be no second document.
2. **Durable key** `ingest:<batch_id>` in `StateStore` (set by the Activity **after** a
   successful write of L0/L1/L2 and status). A repeated event sees the key and skips the
   batch.

**A closed failed run** is not replayed by `USE_EXISTING`/`REJECT_DUPLICATE`: the key is
not set, so the files remain in the input/corpus and the **detector's rescan** picks up the
batch anew (spec:523 "No lost files").

### CLI

```bash
uv run anlp-temporal worker                        # Worker until Ctrl+C
uv run anlp-temporal start-ingest --folder workspace/input   # manual start (demo)
```

`start-ingest` assembles a batch of the folder's ready files (it accepts both `input` and
`workspace/input`), skips the batch if the durable key is set, and otherwise starts
`IngestWorkflow` with dedup, waiting for `IngestSummary`.

### Data contracts (M0/M2)

`anlp_temporal/contracts.py` — pydantic models of the Workflow input/output, **sandbox-safe**
(they import only `pydantic`; no `langchain`/`elasticsearch`/`anlp_*`), because both
`workflows.py` in the Temporal sandbox and `activities.py` read them:

- `IngestRequest` = `{folder, batch_id, policy}`;
  `ActivityPolicy` = `{maximum_attempts, heartbeat_seconds, start_to_close_seconds}`;
  `IngestSummary` = `{documents, fragments, batch_id, status}`;
- `ReportRef` = `{report_id, path, period, documents_covered, documents_total, status}`
  (the report text is in the file, not in Temporal history).

Durable keys: `ingest:<batch_id>` (Task 1), `report:<period>` (Task 2) — the helpers
`ingest_batch_key` / `report_period_key`. `STATE_TASK_ID = "lab04-temporal"` — the shared
`task_id`: the detector reads the key, the Activity sets it with the same `task_id`.

---

## 6. Schedule and topic reports (M3, Task 2)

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

- **`reports.py`** — `freeze_scope()` (freezes `document_id` from L0 via Lab 03's
  `elastic_backend`), `publish_report(...)` (file
  `workspace/data/_reports/topics_<period>.md`, upsert into `anlp_l0_reports` by
  `report_id = sha1(period)`, update of `_reports/index.json` with history and `latest`),
  `reports_list()` / `reports_open()`.
- **`bootstrap_es.py`** — mapping of `anlp_l0_reports` via `anlp_core.es.ensure_index`
  (idempotent; no vectors — the report opens by `report_id`).
- **`prompt.py`** — the system prompt for a **corpus-level cross-document review**: walk L1
  of all documents in scope, merge related topics, confirm against L2
  (`document_id`/`fragment_id`), mark unread/`partial`, block `DATA_SAFETY`.
- **`activities.py`** — `freeze_scope_activity`, `analyze_activity` (assembles the Lab 03
  `NavStack` + `build_main_agent` inside the Lab 02 `build_harness`,
  `settings=settings_for_lab("lab04-temporal")`, `thread_id=f"report:{period}"`,
  periodic `activity.heartbeat()`, writes a markdown draft to a file and returns a light
  `ReportDraft`), `publish_report_activity` (sets the durable key after publication). The
  test hook `LAB04_FAIL_ANALYZE_ONCE=1` — a reproducible trace of "Activity failed → retry
  → `partial` without a duplicate report".
- **`workflows.py`** — `TopicReportWorkflow`: `period` is an input argument; with an empty
  period — a deterministic `workflow.now().strftime("%Y-%m-%dT%H:%M")` (not
  `datetime.now()`). Imports — only `temporalio` + `contracts`.
- **`activities.py` — assembly of the analysis harness (`_build_report_harness`).** Lab 03's
  `build_main_agent` uses the shared `main_prompt()` ("answer the question"), while Task 2 is
  a **corpus review**. Therefore the analysis assembles the Lab 02 harness **directly**:
  Lab 03's search tools (`build_search_tools`) + our `topic_review_prompt`.
  We do not connect delegation — the review runs with a single agent so that scope coverage
  is observable (and not hidden in nested runs). `include_mcp=False`.
- **Coverage — from the trace (`coverage_from_trace`).** Compaction collapses earlier
  messages, so the final message list loses some references to `document_id` (a real run
  gave 1/15 with 15 L1 read). We take coverage from the `tool_result` events of the run's
  JSONL trace: it records every tool result.
- **`schedules.py`** — `create_schedule(TEMPORAL_SCHEDULE_ID, Schedule(...))`
  **positionally**, `ScheduleSpec(intervals=[ScheduleIntervalSpec(every=...)])`,
  `SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP)`; `list_schedules`,
  `trigger_schedule`, `pause_schedule` (`ScheduleHandle.pause`), `stop_schedule`
  (`ScheduleHandle.delete`).

### Why the report is a separate index and not `anlp_l0`

We do **not** put the report in `anlp_l0`: it would become an input document of the analysis
and violate Lab 04 spec:509 ("reports are excluded from the input data"). Instead —
`anlp_l0_reports` + `_reports/index.json` ("entry in corpus structure", spec:536), and
ingestion additionally excludes `_reports/` with the additive `exclude_dirs=("_reports",)`.
The analysis reads the scope from `anlp_l0`, where there are no reports.

### Two-level idempotency of the report

1. **`report_id = sha1(period)`** — the `_id` of the record in `anlp_l0_reports` and the key
   in `_reports/index.json`: a repeated publication overwrites the same record.
2. **Durable key `report:<period>`** in `StateStore` — set by `publish_report_activity`
   **after** a successful write of the file + index + `index.json`.

`LAB04_FAIL_ANALYZE_ONCE` gives one retry of `analyze_activity`; publication is still
single (the key and `report_id` prevent a duplicate).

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

> The report period is formed when it fires (`workflow.now()`), so `schedule-trigger` at
> different minutes yields different reports, while a repeated trigger in the same minute
> reuses the run (dedup by `report_id`/`report:<period>`).

---

## 7. Tests and verification

```bash
uv sync --all-packages
uv run pytest lab04-temporal -q     # 112 passed
uv run mypy --strict common lab01-agent lab02-harness lab03-navigation lab04-temporal
uv run pyright
```

Deterministic tests (no LLM and no network) cover:

- **M1 (detector):** file filtering (extensions/temporary names), the stability window and
  its restart when a file changes, `batch_id` (determinism and dependence on the set), dedup
  by durable key, rescan-on-restart (with and without the key), the CLI parser and
  `detect-once` output;
- **M2 (Activity):** organization `input → data` and name conflict, `safe_path` (escape is
  rejected), idempotent catalog registration, `indexed`/`error` status and setting the
  durable key **only** after success, `heartbeat` (`ActivityEnvironment`);
- **M2 (Workflow/Client/Worker):** a real local dev-server
  (`WorkflowEnvironment.start_local`, pydantic converter) — a successful run, Activity
  retries, dedup `USE_EXISTING` (running) and `REJECT_DUPLICATE` (closed successful),
  rescan after a failed run, `start-ingest`;
- **M2 (integration):** the end-to-end Activity path with Lab 03's real `ingest_folder`
  (fake ES + deterministic embeddings, without LLM/MCP) — L0/L1/L2 by stable `_id`,
  idempotency of repeated ingestion;
- **M3 (reports):** `freeze_scope` (order/hash), `publish_report` (file + index + registry,
  idempotency by `report_id`, history/`latest`), `reports_list`/`reports_open`, the
  `anlp_l0_reports` mapping and idempotent bootstrap, the prompt (corpus-level, `DATA_SAFETY`);
- **M3 (Activity):** `freeze_scope_activity`/`analyze_activity` (draft in a file, light
  `ReportDraft`), `LAB04_FAIL_ANALYZE_ONCE` (fails once, then passes),
  `publish_report_activity` (durable key after publication);
- **M3 (Workflow/Schedule/Client):** a real dev-server — report publication
  (`completed`), `partial` under `LAB04_FAIL_ANALYZE_ONCE` without a duplicate, the
  deterministic period fallback, the Schedule lifecycle (create/list/trigger/pause/stop);
- **sandbox-safety:** `contracts` and `workflows` do not pull in `langchain`/`elasticsearch`/
  `anlp_*` (checked in a clean subprocess).
- **M4 (`test_auto_ingest_and_coverage.py`):** `run_detect_watch` **itself** starts
  `IngestWorkflow` for a stable batch (a real `WorkflowEnvironment`) and skips an already
  processed batch by the durable key; `coverage_from_trace` collects `document_id` from
  `tool_result` events (and does not fail on a missing trace); `topic_review_prompt`
  contains the period/scope size/`DATA_SAFETY`; `run_analysis` computes coverage from the
  trace and sets `completed` for a full scope; `should_fail_once` — once per period
  (durable counter `analyze-fail:<period>`).

> **The test package is named `lab04_tests`, not `tests`.** The plan proposed
> `tests/__init__.py` to avoid the Lab 03 pitfall (`Duplicate module named
> "conftest"`), but with a shared `mypy_path` the name `tests` conflicts with the already
> existing package `tests` in Lab 03 (`Duplicate module named "tests"`). A unique package
> name removes the collision and lets mypy/pyright actually check the Lab 04 tests.

---

## 8. Real runs (M4): data, traces, verification scenarios

The M4 run is on a **dev-server** (Temporal CLI 1.10.2 from the SDK cache; `temporal` is not
in `PATH` — the README gives `brew install`/docker fallback), Worker + Elasticsearch
(`docker compose`, health `yellow`) + OpenRouter (`baai/bge-m3`, dim 1024).

### 8.1 Data

- The corpus is generated deterministically: `uv run python lab04-temporal/seed_lab04_corpus.py`
  (`seed_lab04_corpus.py`) — **12 documents** in 4 topics (`agents`, `reliability`,
  `search`, `storage`) + Lab 01-compatible `workspace/manifest.json` and
  `workspace/catalog.json`. The format is compatible with
  `lab03-navigation/tests/seed_corpus.py` (`build_corpus_levels`), so
  `document_id`/`fragment_id` are deterministic.
- `workspace/input/` — 2 files for auto-ingest (`inverted-index.md`,
  `agents/agent-delegation.md`) and a new-topic file (`tracing.md`, topic "Observability")
  for the next period. `_reports/` is empty at startup.
- **Final corpus — 16 documents / 119 fragments** (12 base + `tracing.md` +
  `caching.md` + root `inverted-index.md` + `agents/agent-delegation.md`). `catalog.json`
  and `manifest.json` are regenerated for the final corpus; `_reports/` does not enter the
  catalog (additive `exclude_dirs`).

### 8.2 Auto-ingest (Task 1, without a manual command)

```
detect-watch → start_ingest → IngestWorkflow → ingest_activity → run_ingestion (Lab 03)
```

| Batch | Files | `Workflow ID` | `Run ID` | Result | Traces |
|---|---|---|---|---|---|
| `9b859389e0a83fd8` | 14 (base corpus + 2) | `ingest-9b859389e0a83fd8` | `01a26ce2-8383-76ed-…` | `{documents:14, fragments:109}` | `ingest-9b859389e0a83fd8-0dd3e1….jsonl` |
| `b9181175cf4fa5ff` | 1 (`tracing.md`) | `ingest-b9181175cf4fa5ff` | `01a26ce5-086b-7622-…` | `{documents:15, fragments:114}` | `ingest-b9181175cf4fa5ff-bdd2f3….jsonl` |
| `810a2cfd36e1752e` | 1 (`caching.md`) | `ingest-810a2cfd36e1752e` | `01a26ced-eb11-7b7d-…` | `{documents:16, fragments:119}` | `ingest-810a2cfd36e1752e-2d1342….jsonl` |

- The `detect-watch` detector **itself** starts `IngestWorkflow` for a stable batch
  (`action: "ingest"`) — no manual `start-ingest` is needed (this is the "automatic
  ingestion"). All three Workflows are `COMPLETED`, `HistoryLength 11`, `Activity attempts = 1`.
- ES after ingestion: `anlp_l0` 15→16, `anlp_l1`, `anlp_l2` — for the final corpus;
  `catalog.json` — all records `indexed`.

### 8.3 ≥2 Schedule runs → separate reports on L0 (Task 2)

| Period | `Workflow ID` | Result | File |
|---|---|---|---|
| `2026-12-13T00:55` | `anlp-topic-report-run-2026-12-13T00:55:02Z` | 15/15, `completed` | `_reports/topics_2026-12-13T00:55.md` |
| `2026-12-13T00:56` | `anlp-topic-report-run-2026-12-13T00:56:02Z` | 15/15, `completed` | `_reports/topics_2026-12-13T00:56.md` |
| `2026-12-13T00:58` | `anlp-topic-report-run-2026-12-13T00:58:03Z` | 15/15, `completed` | `_reports/topics_2026-12-13T00:58.md` |
| `2026-12-13T01:00` | `anlp-topic-report-run-2026-12-13T01:00:00Z` | 15/15, `completed` | `_reports/topics_2026-12-13T01:00.md` |
| `2026-12-13T01:04` | `anlp-topic-report-run-2026-12-13T01:04:46Z` | **16/16**, `completed` | `_reports/topics_2026-12-13T01:04.md` |

- Each run produces **exactly one** report: a markdown file + a record in `anlp_l0_reports`
  (`_id = report_id = sha1(period)`) + a record in `_reports/index.json` (history +
  `latest`). The Workflow is `COMPLETED`, `HistoryLength 23`, three Activities
  (`freeze_scope` → `analyze` → `publish_report`), the result is a light `ReportRef`
  (the large text is in the file).
- Reports open "from L0": `uv run anlp-temporal reports-open <report_id>` prints the
  markdown from the registry. `_reports/` is excluded from the analysis input data
  (`run_ingestion(exclude_dirs=("_reports",))`, `register_corpus` too).

### 8.4 Worker restart in the middle of processing (no losses/duplicates)

During the analysis `2026-12-13T00:58`, the Worker was stopped and started again. The
Workflow history shows `Activity attempts = [1, 2, 1]`: `analyze_activity` failed with
`heartbeat timeout` (the Worker was not sending heartbeats), Temporal replayed the Activity,
the new Worker **continued the saved harness task** (`thread_id=f"report:<period>"`,
checkpointer `AsyncSqliteSaver`), and the report was published **once**. Two traces of the
same period (`report-2026-12-13T00:58-00d9f282….jsonl` — interrupted, 46 records;
`report-2026-12-13T00:58-c13cefa7….jsonl` — continuation, 142 records) record the
interruption and the continuation. `heartbeat_timeout` + periodic `activity.heartbeat()`
give a fast restart without waiting for `start_to_close_timeout`.

### 8.5 Failure/limit → retry without a duplicate report

The hook `LAB04_FAIL_ANALYZE_ONCE=1` (the counter is the durable key `analyze-fail:<period>`):

- run `2026-12-13T01:00`: `analyze_activity` `attempt 1` failed with
  `lastFailure = "LAB04_FAIL_ANALYZE_ONCE: анализ 2026-12-13T01:00 падает один раз"`,
  `attempt 2` — success; Workflow `COMPLETED`, report status `completed`.
- **No duplicate:** `_reports/index.json` contains **exactly one** record `2026-12-13T01:00`
  (verified), the record in `anlp_l0_reports` is by the same `report_id`, the durable key
  `report:<period>` is set after successful publication.
- `Activity attempts = [1, 2, 1]` is visible in `temporal workflow describe`/`show`.

### 8.6 Corpus growth

1. A file of a **new topic** was placed in `workspace/input/` (`tracing.md`, "Observability").
2. `detect-watch` **automatically** ingested it (`ingest-b9181175cf4fa5ff`,
   `documents: 15`).
3. The report `2026-12-13T00:56` already covered the new topic "Observability: tracing"
   (15/15).
4. Then `caching.md` was added (topic "Caching") → auto-ingest
   (`ingest-810a2cfd36e1752e`, `documents: 16`) → the report `2026-12-13T01:04` covered
   **16/16**, including "Caching"; the **previous 4 reports are preserved** in the
   `_reports/index.json` history.

### 8.7 Traces

`lab04-temporal/traces/*.jsonl` (9 files) — auto-ingest (3), Schedule runs (5), Worker
restart (2 traces of one period). The format is JSONL from `anlp_core.trace.Tracer`
(`message`/`tool_call`/`tool_result`/`context_estimate`/`usage_reconciled`);
`run_id` in every line. **No secrets:**
`rg -n "sk-|OPENROUTER_API_KEY" lab04-temporal/traces/` → empty. `Workflow ID`/`Run ID`/
`Activity attempts` come from `temporal workflow describe`, the harness `task_id` —
`ingest:<batch_id>` / `report:<period>`.

---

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
