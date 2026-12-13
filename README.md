# advanced-nlp-labs

A monorepo for the **Advanced NLP — Agent Systems Engineering** labs (ITMO). Four sequential
labs form one system: a harness for LLMs with built-in agents.

## Labs

| Lab | Package | Topic | README |
|---|---|---|---|
| Lab 01 | `anlp-agent` | Agent: LangGraph ReAct, 8 tools, MCP, skills | [lab01-agent/README.md](lab01-agent/README.md) |
| Lab 02 | `anlp-harness` | Harness: context, guardrails, recovery | [lab02-harness/README.md](lab02-harness/README.md) |
| Lab 03 | `anlp-nav` | Hybrid navigational search (L0/L1/L2) | [lab03-navigation/README.md](lab03-navigation/README.md) |
| Lab 04 | `anlp-temporal` | Temporal: auto-ingest and topic reports | [lab04-temporal/README.md](lab04-temporal/README.md) |

Labs 01–04 are submitted (tags `lab01`, `lab02`, `lab03`, `lab04`).

![System: four labs as a pipeline over a shared foundation](docs/diagrams/pipeline.svg)

*The four labs form a single "raw files → reports" pipeline; all build on the shared
`common/anlp_core`.*

### Target use: the action chain

![Target use: new files → indexed corpus → search or scheduled report](docs/diagrams/usage-chain.svg)

*The intended path in one pass: new files are detected and ingested into the L0/L1/L2 corpus;
the corpus then serves either an on-demand question (with L2 citations) or a scheduled topic
report published on L0. Both write paths are idempotent — a durable `ingest:<batch>` key and
an upsert by `report_id`.*

## Structure

```
advanced-nlp-labs/
├── common/anlp_core/     # shared lab-agnostic foundation
├── lab01-agent/          # anlp-agent
├── lab02-harness/        # anlp-harness
├── lab03-navigation/     # anlp-nav
├── lab04-temporal/       # anlp-temporal
├── docs/                 # architecture and data contracts
├── docker-compose.yml    # Elasticsearch (+ Temporal dev, Langfuse)
└── pyproject.toml        # uv workspace
```

Package dependencies are linear: `anlp-core` → `anlp-agent` → `anlp-harness` →
`anlp-nav` → `anlp-temporal`. Architecture — [docs/architecture.md](docs/architecture.md),
data contracts — [docs/data-contracts.md](docs/data-contracts.md).

## Quick start

```bash
cp .env.example .env          # add OPENROUTER_API_KEY
uv sync --all-packages
docker compose up -d          # Elasticsearch 8.x
```

Lab 01 (organizer, 8 tools, MCP, skills):

```bash
uv run python -m anlp_agent.bootstrap_es
uv run anlp-agent chat
```

Lab 02 (harness: budgets, compaction, recovery):

```bash
cd lab02-harness && uv run python tests/seed_corpus.py && cd ..
uv run anlp-harness --task-id demo chat
```

Lab 03 (navigational search L0/L1/L2):

```bash
cd lab03-navigation && uv run python tests/seed_corpus.py && cd ..
uv run python -m anlp_nav.bootstrap_es
uv run anlp-nav ingest --folder workspace/data
uv run anlp-nav --task-id demo chat
```

Lab 04 (Temporal: auto-ingest + topic reports) — needs a Temporal dev-server:

```bash
brew install temporal                       # or the docker fallback, see the lab README
temporal server start-dev &                 # gRPC :7233, UI :8233
uv run anlp-temporal worker &               # Worker (Workflows + Activities)
uv run python lab04-temporal/seed_lab04_corpus.py   # corpus + manifest/catalog
uv run anlp-temporal detect-watch           # the detector starts ingest of new files itself
uv run python -m anlp_temporal.bootstrap_es # report index anlp_l0_reports
uv run anlp-temporal schedule-create --interval 300  # report schedule
uv run anlp-temporal reports                # report registry (_reports/index.json)
```

Each lab's `README.md` has the details.

## Development

```bash
uv run pytest -q                               # all tests (common + lab01–04)
uv run pytest lab04-temporal -q                # a single lab's tests
uv run mypy --strict common lab01-agent lab02-harness lab03-navigation lab04-temporal
uv run pyright
```

Style: Python 3.11, `from __future__ import annotations`, `@beartype`,
`mypy --strict`/`pyright --strict`. Git: conventional commits in Russian, one branch and tag
per lab.
