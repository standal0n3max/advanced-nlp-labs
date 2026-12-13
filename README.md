# advanced-nlp-labs

Монорепозиторий лабораторных **Advanced NLP — Agent Systems Engineering** (ИТМО).
Четыре последовательные лабы образуют одну систему: харнесс для LLM со встроенными
агентами.

## Лабораторные

| Лаба | Пакет | Тема | README |
|---|---|---|---|
| Lab 01 | `anlp-agent` | Agent: LangGraph ReAct, 8 tools, MCP, skills | [lab01-agent/README.md](lab01-agent/README.md) |
| Lab 02 | `anlp-harness` | Harness: контекст, guardrails, восстановление | [lab02-harness/README.md](lab02-harness/README.md) |
| Lab 03 | `anlp-nav` | Hybrid navigational search (L0/L1/L2) | [lab03-navigation/README.md](lab03-navigation/README.md) |
| Lab 04 | `anlp-temporal` | Temporal: авто-ингест и отчёты по темам | [lab04-temporal/README.md](lab04-temporal/README.md) |

Lab 01–04 сданы (теги `lab01`, `lab02`, `lab03`, `lab04`).

![Система: четыре лабы как конвейер над общим фундаментом](docs/diagrams/pipeline.svg)

*Четыре лабы образуют один конвейер «сырые файлы → отчёты»; все опираются на общий
`common/anlp_core`.*

## Структура

```
advanced-nlp-labs/
├── common/anlp_core/     # общий lab-агностичный фундамент
├── lab01-agent/          # anlp-agent
├── lab02-harness/        # anlp-harness
├── lab03-navigation/     # anlp-nav
├── lab04-temporal/       # anlp-temporal
├── docs/                 # архитектура и контракты данных
├── docker-compose.yml    # Elasticsearch (+ Temporal dev, Langfuse)
└── pyproject.toml        # uv workspace
```

Зависимости пакетов линейные: `anlp-core` → `anlp-agent` → `anlp-harness` →
`anlp-nav` → `anlp-temporal`. Архитектура — [docs/architecture.md](docs/architecture.md),
контракты данных — [docs/data-contracts.md](docs/data-contracts.md).

## Быстрый старт

```bash
cp .env.example .env          # вписать OPENROUTER_API_KEY
uv sync --all-packages
docker compose up -d          # Elasticsearch 8.x
```

Lab 01 (органайзер, 8 инструментов, MCP, навыки):

```bash
uv run python -m anlp_agent.bootstrap_es
uv run anlp-agent chat
```

Lab 02 (харнесс: бюджеты, компактификация, восстановление):

```bash
cd lab02-harness && uv run python tests/seed_corpus.py && cd ..
uv run anlp-harness --task-id demo chat
```

Lab 03 (навигационный поиск L0/L1/L2):

```bash
cd lab03-navigation && uv run python tests/seed_corpus.py && cd ..
uv run python -m anlp_nav.bootstrap_es
uv run anlp-nav ingest --folder workspace/data
uv run anlp-nav --task-id demo chat
```

Lab 04 (Temporal: авто-ингест + отчёты по темам) — нужен Temporal dev-server:

```bash
brew install temporal                       # или docker-fallback, см. README лабы
temporal server start-dev &                 # gRPC :7233, UI :8233
uv run anlp-temporal worker &               # Worker (Workflows + Activities)
uv run python lab04-temporal/seed_lab04_corpus.py   # корпус + manifest/catalog
uv run anlp-temporal detect-watch           # детектор сам стартует ингест новых файлов
uv run python -m anlp_temporal.bootstrap_es # индекс отчётов anlp_l0_reports
uv run anlp-temporal schedule-create --interval 300  # расписание отчётов
uv run anlp-temporal reports                # реестр отчётов (_reports/index.json)
```

Подробности по каждой лабе — в её `README.md`.

## Разработка

```bash
uv run pytest -q                               # все тесты (common + lab01–04)
uv run pytest lab04-temporal -q                # тесты отдельной лабы
uv run mypy --strict common lab01-agent lab02-harness lab03-navigation lab04-temporal
uv run pyright
```

Стиль: Python 3.11, `from __future__ import annotations`, `@beartype`,
`mypy --strict`/`pyright --strict`. Git: conventional commits на русском,
ветка и тег на каждую лабу.
