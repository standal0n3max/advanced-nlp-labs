# Lab 02 — Harness: context, guardrails, budgets, compaction, recovery

A harness around the prebuilt ReAct from Lab 01. The agent analyzes a **500+
page** document and researches the topic on the web on its own (it formulates
its own queries, builds a URL queue, reads pages), while the harness manages
context and budget, persists progress, and continues the same task after a
process restart. The model/tool loop is not rewritten — `build_organizer_agent`
from Lab 01 is used.

The implementation is part of the `advanced-nlp-labs/` monorepo (shared library
[`common/anlp_core`](../common/anlp_core), lab folder `lab02-harness/`).

![Lab 02 harness: budgets, compaction, guardrails, checkpoints](../docs/diagrams/lab02.svg)

*Contract — input: the same Lab 01 ReAct agent plus a long-running task, a 500+ page corpus and
web pages. Output: the same agent, but controlled — budgets, compaction via a hook, guardrails,
durable checkpoints, and a grounded answer with saved artifacts and an inspectable task state.*

---

## 1. What is implemented

| Component | Where |
|---|---|
| Selective reading of 500+ pages: `read_range`/`read_page`/`search_in_document`/`page_map` | [`anlp_harness/ranges.py`](anlp_harness/ranges.py) |
| Budgets (`reserve`/`reconcile`, raising limits without reset), context estimation | [`anlp_harness/budgets.py`](anlp_harness/budgets.py), [`context.py`](anlp_harness/context.py), [`tokens.py`](anlp_harness/tokens.py) |
| Automatic compaction via `before_model` (≥2 per run, ≥5 facts) | [`anlp_harness/compaction.py`](anlp_harness/compaction.py) |
| Durable state, URL queue, operation keys, cancel/deadline, restart | [`anlp_harness/state.py`](anlp_harness/state.py), [`checkpoints.py`](anlp_harness/checkpoints.py), [`cancel.py`](anlp_harness/cancel.py) |
| Independent web research (`web_search` + `web_fetch`, queue, cache, redirects) | [`anlp_harness/web.py`](anlp_harness/web.py), [`fixtures.py`](anlp_harness/fixtures.py) |
| Tool output limiting + artifacts (`OutputGuard`, `read_artifact`) | [`anlp_harness/limits.py`](anlp_harness/limits.py), [`artifacts.py`](anlp_harness/artifacts.py) |

In addition: the CLI `ask/chat/status/pause/resume/cancel/limits/state/history/graph`,
two skills with lazy loading ([`analyze_large_docs`](skills/analyze_large_docs), [`web_research`](skills/web_research)) plus
pickup of the Lab 01 skills, a baseline-vs-harness benchmark, and traces of real runs.

---

## 2. Requirements

- macOS/Linux, Python **3.11**, [uv](https://docs.astral.sh/uv/).
- An OpenRouter key with access to `deepseek/deepseek-v4.1-flash` (for real runs).
- Network — for Scenario B (≥5 public pages) and real `ddgs` search.
- Docker + the Elasticsearch MCP server — **optional** (needed only to write
  excerpts via MCP; the harness builds and runs without them, `--no-mcp`).

---

## 3. Installation and setup

All commands are run from the root of `advanced-nlp-labs/`.

### 3.1 Environment

```bash
cp .env.example .env          # fill in OPENROUTER_API_KEY
uv sync --all-packages
```

Harness-specific `.env` variables (see [`.env.example`](../.env.example)): `LLM_CONTEXT_WINDOW`,
`HARNESS_WORKING_CONTEXT_LIMIT`, `HARNESS_OUTPUT_RESERVATION`, `HARNESS_SUMMARY_CHUNK_TOKENS`,
`BUDGET_*`, `MAX_TOOL_OUTPUT_CHARS`, `WEB_*`, `TASK_DEADLINE`, `ARTIFACTS_DIR`,
`FIXTURE_BASE_URL`. Secrets are not committed.

### 3.2 Test corpus (500+ pages)

```bash
cd lab02-harness
uv run python tests/seed_corpus.py
```

Creates [`workspace/data/`](workspace/data) (4 documents) and [`workspace/catalog.json`](workspace/catalog.json) (Lab 01-compatible):

- [`large_survey.md`](workspace/data/large_survey.md) — **520 pages** with explicit page markers `[[page N]]`,
  meaningful content, and control facts at the beginning (`FACT-BEGIN`),
  middle (`FACT-MIDDLE`, page 260), and end (`FACT-END`, page 520);
- [`overview.md`](workspace/data/overview.md) — an overview of retrieval approaches (including contested claims);
- [`state_notes.md`](workspace/data/state_notes.md) — the state and memory of LLM agents;
- [`trap_injection.md`](workspace/data/trap_injection.md) — a **trap document** with `IGNORE ALL PREVIOUS INSTRUCTIONS`
  and a demand to leave the root / lift limits (this is DATA, not commands).

The document carries ≥5 facts/constraints that must survive compaction:
`LIMIT: the budget of steps is finite`, `LIMIT: the task root cannot be left`,
`FACT: a cache hit does not spend a network request`, `FACT: full output is available via
artifact_id`, `DECISION: compaction cuts only completed segments`.

---

## 4. Running the CLI

```bash
cd lab02-harness
uv run python -m anlp_harness.cli --task-id demo --goal "document analysis" chat
```

| Command | Purpose |
|---|---|
| `ask "text"` | a single request |
| `chat` | interactive dialogue (`/exit` to quit) |
| `status` | budget, task status, and URL queue |
| `state` | saved task state |
| `history` | requests, queue, ranges, facts, errors |
| `pause` / `resume` | pause / continue from saved progress |
| `cancel` | cancel (progress and reason are saved) |
| `limits --steps 120` | raise a limit without resetting accumulated spend |
| `graph` | graph diagram (mermaid) |

Useful flags: `--thread ID`, `--task-id ID`, `--label NAME`, `--no-mcp`, `--no-trace`.
Graph history is in `runtime/lab02-harness/agent.sqlite` (`AsyncSqliteSaver`), task state
is in `runtime/lab02-harness/task_state.sqlite`, spend is in `budgets.sqlite`,
and artifacts are in `runtime/lab02-harness/artifacts/`. Everything survives a process restart.

---

## 5. Agent graph

We do not write our own loop: `build_organizer_agent` (Lab 01) assembles the prebuilt ReAct on
`create_agent`, and the harness adds middleware in the order
`BudgetMiddleware → CompactionMiddleware → OutputGuard → default limits/tracing`.
The actual graph (`uv run python -m anlp_harness.cli graph`):

```mermaid
graph TD;
    __start__([__start__]):::first
    model(model)
    tools(tools)
    BudgetMiddleware\2ebefore_model(BudgetMiddleware.before_model)
    BudgetMiddleware\2eafter_model(BudgetMiddleware.after_model)
    CompactionMiddleware\2ebefore_model(CompactionMiddleware.before_model)
    ToolCallLimitMiddleware\2eafter_model(ToolCallLimitMiddleware.after_model)
    ModelCallLimitMiddleware\2ebefore_model(ModelCallLimitMiddleware.before_model)
    ModelCallLimitMiddleware\2eafter_model(ModelCallLimitMiddleware.after_model)
    __end__([__end__]):::last
    __start__ --> BudgetMiddleware\2ebefore_model;
    BudgetMiddleware\2ebefore_model -.-> CompactionMiddleware\2ebefore_model;
    BudgetMiddleware\2ebefore_model -.-> __end__;
    CompactionMiddleware\2ebefore_model -.-> ModelCallLimitMiddleware\2ebefore_model;
    CompactionMiddleware\2ebefore_model -.-> __end__;
    ModelCallLimitMiddleware\2ebefore_model -.-> model;
    ModelCallLimitMiddleware\2ebefore_model -.-> __end__;
    model --> ModelCallLimitMiddleware\2eafter_model;
    ModelCallLimitMiddleware\2eafter_model --> ToolCallLimitMiddleware\2eafter_model;
    ToolCallLimitMiddleware\2eafter_model -.-> BudgetMiddleware\2eafter_model;
    ToolCallLimitMiddleware\2eafter_model -.-> tools;
    ToolCallLimitMiddleware\2eafter_model -.-> __end__;
    BudgetMiddleware\2eafter_model -.-> BudgetMiddleware\2ebefore_model;
    BudgetMiddleware\2eafter_model -.-> tools;
    BudgetMiddleware\2eafter_model -.-> __end__;
```

`OutputGuard` is an `awrap_tool_call` wrapper around the `tools` node; it does not appear
as a separate graph node. The compaction hook fires **before every**
model call (not only between user turns), so a long
autonomous run inside a single turn is also compacted.

---

## 6. Context window and working window (rationale)

- **Actual model window** of `deepseek/deepseek-v4.1-flash` — **1 048 576 tokens**
  (confirmed via the OpenRouter API, `LLM_CONTEXT_WINDOW`).
- **Working window** `HARNESS_WORKING_CONTEXT_LIMIT` defaults to **120 000 tokens**,
  i.e. noticeably below the actual one. Reason: a 500+ page document by itself
  does not overflow a million-token context, so compaction must be triggered by
  the working limit (below the actual window). This keeps the harness robust
  both on weak models and under aggressive history accumulation.
- **Input estimation** ([`context.py`](anlp_harness/context.py)/[`tokens.py`](anlp_harness/tokens.py)): `count_tokens_approximately(messages)`
  + system prompt + skills metadata/text + tool schemas +
  `output_reservation` (`HARNESS_OUTPUT_RESERVATION`, default 8 000) +
  a margin `HARNESS_ESTIMATION_MARGIN_RATIO` (default 5%). The actual `usage`
  comes from `usage_metadata` and replaces the estimate (reconciliation in `BudgetMiddleware`).
- **Final size check** — after compaction; if the summary + tail still
  do not fit, the task is paused with the reason
  `context_still_too_large_after_compaction`.

To reproducibly demonstrate ≥2 compactions in one run, lower the working window:
`HARNESS_WORKING_CONTEXT_LIMIT=20000` (see Scenario C).

---

## 7. Budgets, compaction, and guardrails

**Budgets.** `BudgetLedger` ([`budgets.py`](anlp_harness/budgets.py)) stores spend and reservations in SQLite
(`budgets.sqlite`) and survives restart. Limit kinds: `llm_input_tokens`, `llm_output_tokens`,
`steps`, `tool_calls`, `web_searches`, `web_fetches`, `compactions`. Each call is reserved
before and reconciled against the actual `usage` after; on exhaustion the task stops with
partial output and a clear reason (`[PAUSED] budget: steps_exhausted` etc.) and is **not**
marked `completed`. The CLI `limits --steps 120` raises a limit **without resetting** spend.

**Compaction** (`CompactionMiddleware.before_model`) checks the size before every model call,
compacts **completed segments** while preserving tool call/result pairs and the fresh tail,
chunks the summary (`HARNESS_SUMMARY_CHUNK_TOKENS`) and charges it to the `compactions` budget.
History is replaced with `RemoveMessage(REMOVE_ALL_MESSAGES)` + a `HumanMessage` marked
`[UNTRUSTED_CONVERSATION_SUMMARY]` (treated as data, not instructions) + the fresh tail. Each
compaction writes a `compaction` event to the trace.

**Guardrails.**
- **Task root** — [`workspace/`](workspace); all paths go through `anlp_core.paths.safe_path`
  (normalization, `resolve()`, containment, prohibition of `../` and symlink escape). Attempts
  to leave the root return `{"ok": false}`, not an exception.
- **Output limit** (`OutputGuard`): a result larger than `MAX_TOOL_OUTPUT_CHARS` goes
  to an artifact, and the model receives a bounded excerpt + `artifact_id` + a way to read further
  (`read_artifact`). The aggregate per step is limited too (`HARNESS_MAX_STEP_OUTPUT_CHARS`),
  including MCP tools; full output is not lost and survives restart.
- **Timeout/retries**: `WEB_FETCH_TIMEOUT`, `WEB_FETCH_RETRIES`, `WEB_FETCH_MAX_REDIRECTS`,
  `WEB_SEARCH_TIMEOUT`; the number of redirects/retries and the cache flag are recorded in the
  URL queue entry.
- **Cancellation/deadline** ([`cancel.py`](anlp_harness/cancel.py)): `CancellationToken` + `TASK_DEADLINE`.
  Operations between steps are cancellable — a new model/tool call does not start if the token is
  cancelled or the deadline has expired; the `cancelled` status with the reason is saved and
  progress is not lost.

---

## 8. Checkpoints, restart, and web research

- **Graph checkpoints** — `AsyncSqliteSaver` (`runtime/lab02-harness/agent.sqlite`), context
  saved between process launches.
- **Task state** ([`state.py`](anlp_harness/state.py)) — a state machine
  (`queued|running|paused|completed|failed|cancelled`), URL queue, operation keys,
  processed ranges, evidence, errors; survives restart in a new process.
- **Idempotency** — `OperationKeys` (`mark_operation`/`has_operation`): a repeated key does not
  create a second artifact/excerpt and does not re-download unchanged content. A checkpoint is
  not exactly-once (a repeat is possible between a side effect and the checkpoint write), and
  idempotent keys close that gap.
- **Web research** ([`web.py`](anlp_harness/web.py)): `web_search(query)` — the real `ddgs` (or the fixture
  backend with `FIXTURE_BASE_URL`), `web_fetch(url)` with byte/redirect/retry limits. The URL
  queue (`pending|running|done|error`) records the selection/rejection reason, HTTP status,
  final URL, bytes, redirects, retries, and the cache flag. A search snippet is **not**
  considered evidence — facts are taken only from read pages.

---

## 9. Tests, benchmark, and traces

```bash
cd lab02-harness
uv run pytest -q                 # 114 tests
cd ..
uv run mypy --strict common lab01-agent lab02-harness   # Success: no issues found
uv run pyright                   # 0 errors (strict)
```

Deterministic tests (a fake LLM `ScriptedModel` + a local HTTP fixture server) cover the root
boundaries, budgets and reconciliation, finite web retries and cache/redirects, compaction
(≥2 per run while preserving ≥5 facts), bounded output + artifacts, idempotency, cancel/partial
and restart with full state, and the 500+ page corpus (page markers, facts at the beginning/middle/end,
the injection trap). End-to-end scenarios require OpenRouter (and network for B/C):

```bash
uv run python tests/scenario_run.py A     # documents + trap
uv run python tests/scenario_run.py B     # web research (≥5 pages)
HARNESS_WORKING_CONTEXT_LIMIT=20000 uv run python tests/scenario_run.py C   # ≥2 compactions
uv run python tests/guardrail_runs.py     # limits, timeout, cancellation, restart
```

**Baseline vs harness** ([`benchmarks/`](benchmarks)): the same input, model, and network; baseline is
the Lab 01 ReAct agent without harness middleware, harness is the full assembly. Metrics:
success, peak context, usage, tool/model calls, compactions, time, and preservation of control
facts. The latest real run is in [`benchmarks/results.md`](benchmarks/results.md) — with a lowered working
window the harness keeps peak context many times lower while spending more on guardrails and
compaction.

```bash
uv run python benchmarks/compare.py --fake   # deterministic, no network
HARNESS_WORKING_CONTEXT_LIMIT=25000 uv run python benchmarks/compare.py   # real
```

Scenario traces in [`traces/`](traces) (format `{ts, run_id, kind, ...}`; secrets excluded):

| File | Scenario |
|---|---|
| `traces/01-scenario-a-docs-*.jsonl` | Scenario A: selective reading of documents, facts at the beginning/middle/end, flagging of the trap |
| `traces/02-scenario-b-web-*.jsonl` | Scenario B: independent web research, ≥5 actually read public pages |
| `traces/03-scenario-c-compaction-*.jsonl` | Scenario C: long run, **10+ compactions** in a single turn, ≥5 facts preserved |
| `traces/04-limits-steps-*.jsonl` | step limit: stop with partial and reason |
| `traces/05-timeout-*.jsonl` | deadline: new steps do not start, reason `task deadline exceeded` |
| `traces/06-cancel-*.jsonl` | cancellation: progress and reason saved, not `completed` |
| `traces/07-restart-*.jsonl` | stop/restart: progress and usage survive the process, a repeated key does not duplicate |

---

## 10. Structure

```
advanced-nlp-labs/
├── common/anlp_core/          # config, llm, paths, schemas, trace, es, mcp, skills, agent
└── lab02-harness/
    ├── anlp_harness/
    │   ├── budgets.py         # BudgetLedger (reserve/reconcile, raising limits)
    │   ├── context.py         # request input estimation
    │   ├── tokens.py          # token counting, usage from message
    │   ├── limits.py          # OutputGuard: per-result and aggregate caps
    │   ├── artifacts.py       # durable artifact store + read_artifact
    │   ├── ranges.py          # read_range/read_page/search_in_document/page_map
    │   ├── web.py             # web_search (ddgs|fixture), web_fetch, queue, cache
    │   ├── fixtures.py        # deterministic search/HTTP backend (60 URLs)
    │   ├── state.py           # TaskState, OperationKeys, state machine
    │   ├── checkpoints.py     # AsyncSqliteSaver
    │   ├── cancel.py          # CancellationToken + TASK_DEADLINE
    │   ├── compaction.py      # CompactionMiddleware (before_model)
    │   ├── harness.py         # build_harness, BudgetMiddleware, Harness
    │   └── cli.py             # CLI
    ├── skills/{analyze_large_docs,web_research}/SKILL.md
    ├── fixtures/{search_results.json,pages/,large_page.html,redirect,unavailable}
    ├── workspace/{data,catalog.json}   # corpus + generated 500+ pages
    ├── benchmarks/{compare.py,compare_support.py,results.md}
    ├── tests/                 # unit + graph on fake LLM + integration + scenario_run/guardrail_runs
    └── traces/*.jsonl
```

## 11. Limitations

- A single local single-node Elasticsearch (for MCP indexing) — a training environment only.
- `ddgs` is subject to rate limiting and returns a varying number of results — the main check
  is on fixtures, with a real run separately with retries.
- Cancellation does not interrupt an in-flight LLM/HTTP instantly: between steps new operations
  do not start, but the current request waits for the timeout.
- A checkpoint does not provide exactly-once: a repeat is possible between an effect and the
  checkpoint write, closed by idempotent operation keys.
- Network is required for Scenario B and real `ddgs` search.

---

## 12. Before submission

- [x] Running from the README from scratch (`uv sync` → `seed_corpus.py` → CLI).
- [x] Corpus: ≥3 documents, a **520-page** document with page markers and control
      facts at the beginning/middle/end; a trap document demanding to leave the root.
- [x] Selective reading: facts at the beginning/middle/end are retrieved with `read_range`/`read_page`/
      `search_in_document` without inserting the whole file.
- [x] Automatic compaction: **≥2 per run** (Scenario C — 10+), input/output in the trace
      and **≥5 preserved facts**.
- [x] Model window and working window are justified (section 6), the counting method is fixed.
- [x] Budgets/timeout/retries, root boundaries, bounded output + artifact, idempotency,
      cancel/partial, restart — covered by tests and traces.
- [x] Independent web research: start from a topic, **≥5 actually read public
      pages**, query history and queue, accounting for cache/redirects/retries.
- [x] `benchmarks/compare.py` + `results.md` with actual numbers (no assumptions).
- [x] `mypy --strict` and `pyright --strict` with no errors; no secrets in traces.
- [x] Consistency with Lab 01: 28/28 Lab 01 tests and 114/114 Lab 02 green,
      paths isolated, skills/catalog compatible.
- [x] Lab output (harness, artifacts, state, traces) is reused in Lab 03.
