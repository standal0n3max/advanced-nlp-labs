# Data contracts

Shared contracts linking Lab 01 → Lab 03.

## Document catalog (`workspace/catalog.json`)

Implementation — `anlp_core.schemas.CatalogDocument`.

| Field | Type | Meaning |
---|---|---|
| `document_id` | str (UUID) | Stable identity; not derived from the path, survives `move` |
| `original_path` | str | Original path (workspace-relative) |
| `current_path` | str | Current path (workspace-relative) |
| `title` | str | Title |
| `category` | str | Topic/folder |
| `content_hash` | str (sha256) | Content hash (not name/path); survives `move` |
| `indexing_status` | enum | `indexed` \| `pending` \| `error` \| `empty` |

## Elasticsearch excerpt (index `anlp_excerpts`)

Implementation — `anlp_core.schemas.Excerpt`. Mapping — [`lab01-agent/anlp_agent/bootstrap_es.py`](../lab01-agent/anlp_agent/bootstrap_es.py).

| Field | Type | Meaning |
|---|---|---|
| `excerpt_id` | keyword | Stable key = `sha1(document_id + content_hash + start_line + end_line)` |
| `document_id` | keyword | Reference to `CatalogDocument.document_id` |
| `current_path` | keyword | Path at indexing time; updated after `move` |
| `title`, `category` | text/keyword | Metadata |
| `text` | text | Exact fragment of the source text |
| `start_line`, `end_line` | integer | Line range (1-based) |
| `content_hash` | keyword | Hash of the document version |
| `indexed_at` | date | Write time |

Invariants:

- `excerpt.document_id → catalog.document_id` — jump from a match to the file and its folder.
- Re-indexing an unchanged file creates no duplicate (same `excerpt_id`).
- After `move`, `current_path` is updated in the catalog and in Elasticsearch.
- `document_id` is a UUID, not derived from the path, and survives moves.

## L0/L1/L2 levels (Lab 03)

Implementation — `anlp_nav.schemas` (`CorpusDocument`, `DocSummary`, `Fragment`), built by
`anlp_nav.levels`, mapped by `anlp_nav.bootstrap_es`.

### L0 — `anlp_l0` (`CorpusDocument`)

| Field | Type | Meaning |
|---|---|---|
| `corpus_id` | keyword | Corpus identifier (`lab03-navigation`) |
| `document_id` | keyword | Stable ID (compatible with Lab 01) |
| `path` | keyword | Path relative to `workspace/data` |
| `title` | text | Document title |
| `content_hash` | keyword | sha256 of the content |
| `category` | keyword | Topic/folder |
| `l1_pointer` | keyword | Pointer to the L1 record (= `document_id`) |

### L1 — `anlp_l1` (`DocSummary`)

| Field | Type | Meaning |
|---|---|---|
| `document_id` | keyword | Key (matches L0) |
| `title`, `summary` | text | Title and summary (summary is **not** an L2 quote) |
| `structure` | nested | Sections: `section_id`, `title`, `start_line`, `end_line` |
| `category`, `content_hash` | keyword | Version metadata |
| `embedding` | dense_vector (1024, cosine) | Summary embedding |

### L2 — `anlp_l2` (`Fragment`)

| Field | Type | Meaning |
|---|---|---|
| `fragment_id` | keyword | `sha1(document_id + content_hash + start_line + end_line)` |
| `document_id`, `section_id` | keyword | References to L1/L0 and the section |
| `path` | keyword | Source file path |
| `start_line`, `end_line` | integer | Line range (1-based) |
| `text` | text | Exact text fragment |
| `position` | integer | Fragment order within the document |
| `content_hash` | keyword | Version hash |
| `embedding` | dense_vector (1024, cosine) | Fragment embedding |

Invariants:

- `fragment.document_id → l1.document_id → l0.document_id` — an end-to-end chain by ID.
- `fragment` maps to the source file and line range; an L1 summary is never passed off as a
  quote.
- Re-ingesting an unchanged document creates no duplicate (same `document_id`/`fragment_id`).
- The `embedding` dimension matches `LAB03_EMBEDDING_DIM` (otherwise ingestion fails early).
- `manifest.json` (`document_id`/`path`/`title`/`hash`) — a frozen corpus snapshot for Lab 04.

## Temporal contracts and reports (Lab 04)

Implementation — [`lab04-temporal/anlp_temporal/contracts.py`](../lab04-temporal/anlp_temporal/contracts.py) (sandbox-safe pydantic, imports
only `pydantic`), registry — [`anlp_temporal/reports.py`](../lab04-temporal/anlp_temporal/reports.py).

### Workflow input/output ([`contracts.py`](../lab04-temporal/anlp_temporal/contracts.py))

| Model | Fields | Role |
|---|---|---|
| `IngestRequest` | `folder`, `batch_id`, `policy` | input of `IngestWorkflow` |
| `ActivityPolicy` | `maximum_attempts`, `heartbeat_seconds`, `start_to_close_seconds` | Activity retry/timeout |
| `IngestSummary` | `documents`, `fragments`, `batch_id`, `status` | output of `IngestWorkflow` |
| `ReportScope` | `document_ids` (tuple), `corpus_hash` | frozen analysis scope |
| `AnalyzeRequest` | `period`, `scope`, `policy` | input of `analyze_activity` |
| `ReportDraft` | `report_id`, `period`, `title`, `draft_path`, `corpus_hash`, `documents_covered`, `documents_total`, `status` | analysis output (text lives in a file) |
| `ReportRef` | `report_id`, `path`, `period`, `documents_covered`, `documents_total`, `status` | output of `TopicReportWorkflow` |

Only these lightweight models travel through Temporal history: the large markdown report
lives in `_reports/topics_<period>.md`, and the analysis draft in `_reports/draft_<period>.md`.

### Report on L0 — index `anlp_l0_reports`

| Field | Type | Meaning |
|---|---|---|
| `report_id` | keyword | `sha1(period)[:32]` — record `_id` (idempotent upsert) |
| `period` | keyword | Report period (`YYYY-MM-DDTHH:MM`) |
| `path` | keyword | `_reports/topics_<period>.md` |
| `title` | text | Report title |
| `created_at` | date | Publication time (UTC) |
| `documents_covered`, `documents_total` | integer | Scope coverage |
| `status` | keyword | `completed` \| `partial` |
| `corpus_hash` | keyword | `sha1` of the sorted `document_id` list of the frozen scope |

A separate index (**not** `anlp_l0`) so that reports never become analysis input. The
report's entry in the corpus structure is the record in `anlp_l0_reports` plus
[`_reports/index.json`](../lab04-temporal/workspace/data/_reports/index.json).

### [`_reports/index.json`](../lab04-temporal/workspace/data/_reports/index.json)

```json
{"latest": "<report_id>", "reports": [
  {"report_id": "...", "period": "...", "path": "_reports/topics_<period>.md",
   "title": "...", "created_at": "...", "documents_covered": 16,
   "documents_total": 16, "status": "completed"}]}
```

Idempotency: the record is updated by `report_id` (a repeat creates no duplicate), and
`latest` points to the newest report. A report opens "from L0" through the CLI
`reports`/`reports-open`.

### Durable keys (`anlp_harness.state.StateStore`)

`ingest:<batch_id>` (Task 1) and `report:<period>` (Task 2), with the shared `task_id =
"lab04-temporal"`. The key is set **inside the Activity after a successful write** (L0/L1/L2 +
status for ingestion; after publication for a report), so a failed run loses neither the
file nor the report, and a repeat creates no duplicate. The corpus `indexing_status`
(`indexed`/`error`) is confirmed in `catalog.json`.
