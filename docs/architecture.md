# Архитектура `advanced-nlp-labs`

Монорепозиторий четырёх последовательных лабораторных «Agent Systems Engineering».
Плоские каталоги `lab01-agent … lab04-temporal` + общий фундамент `common/anlp_core`.

![Компоненты: общий фундамент и четыре лабы](diagrams/components.svg)

*Общий фундамент `anlp_core` снизу; четыре лабы над ним; линейная цепочка зависимостей.*

## Слои и зависимости пакетов

```mermaid
flowchart TD
    subgraph Common[common/anlp_core — lab-агностично]
        Config[config: Settings + settings_for_lab]
        LLM[llm: build_chat_model + build_embeddings]
        Paths[paths: safe_path]
        Schemas[schemas: CatalogDocument/Excerpt]
        Trace[trace: Tracer + TraceMiddleware]
        ES[es: es_client + ensure_index]
        MCP[mcp: MCP-подключения]
        Skills[skills: лоадер по skills_dirs]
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
        Detect[detect: input-скан + стабильность + durable-ключи]
        Acts[activities: ingest / freeze_scope / analyze / publish_report]
        Reports[reports: anlp_l0_reports + _reports/index.json]
    end
    Common --> L1 --> L2 --> L3 --> L4
```

Зависимости строго линейные: `anlp-core` → `anlp-agent` → `anlp-harness` →
`anlp-nav` → `anlp-temporal`. Каждая лаба самодостаточна для сдачи (свой
README/CLI/tests/traces) и переиспользует предыдущую через публичные точки входа.

## Temporal-автоматизация (Lab 04)

Lab 04 не строит новый ReAct-цикл/планировщик/очередь: Temporal только
**координирует**, весь I/O — в Activity.

| Поток | Цепочка |
|---|---|
| Task 1 (авто-ингест) | `detect.py` (скан `input` + стабильность + чтение durable-ключа) → `client.start_ingest(id="ingest-<batch>", USE_EXISTING + REJECT_DUPLICATE)` → `IngestWorkflow` → `ingest_activity` → `anlp_nav.ingest.run_ingestion` (Lab 03) → L0/L1/L2 + ES |
| Task 2 (отчёты) | `Schedule` (interval, `overlap=SKIP`) → `TopicReportWorkflow` → `freeze_scope_activity` (scope из `anlp_l0`) → `analyze_activity` (Lab 03-агент в харнессе Lab 02) → `publish_report_activity` (файл + `anlp_l0_reports` + `_reports/index.json`) |

Границы: `workflows.py` импортирует только `temporalio` + `contracts.py` (sandbox);
`langchain`/`elasticsearch`/`anlp_*` — только в `activities.py`. Через Temporal history
идут лишь ID и лёгкие pydantic-контракты; крупные тексты — в файлах/артефактах.
Идемпотентность двухуровневая: Temporal ID (`USE_EXISTING`/`REJECT_DUPLICATE`) +
durable-ключи `ingest:<batch_id>`/`report:<period>` в `StateStore` (ставятся в Activity
**после** успешной записи).

## Навигационные уровни (Lab 03)

| Уровень | Индекс ES | Содержимое | Ключ |
|---|---|---|---|
| L0 | `anlp_l0` | каталог корпуса (path/title/category/hash) | `document_id` |
| L1 | `anlp_l1` | summary + структура (секции → L2), `dense_vector` | `document_id` |
| L2 | `anlp_l2` | точные фрагменты текста, `dense_vector` | `fragment_id` |

Навигация строго по ID: **L0 → L1 → L2**; L1 направляет, но не заменяет L2.
`fragment_id = sha1(document_id + content_hash + start_line + end_line)` — тот же
стабильный ключ, что `excerpt_id` в Lab 01. Эмбеддинги — `anlp_core.llm.build_embeddings`
(`baai/bge-m3`, 1024; размерность обязана совпадать с `LAB03_EMBEDDING_DIM`).

## Публичные точки переиспользования

| Пакет | Точка входа | Кто использует |
|---|---|---|
| `anlp-core` | `config.settings_for_lab`, `llm.build_chat_model`/`build_embeddings`, `es.ensure_index`, `mcp.load_mcp_tools`, `skills.*`, `agent.build_agent` | все лабы |
| `anlp-agent` | `anlp_agent.agent.build_organizer_agent` | Lab 02, Lab 03 |
| `anlp-harness` | `anlp_harness.harness.*` (сборка харнесса, checkpoints), `anlp_harness.state.StateStore` (durable-ключи) | Lab 03, Lab 04 |
| `anlp-nav` | `anlp_nav.agents.*`, `anlp_nav.ingest.ingest_folder`/`run_ingestion`, `anlp_nav.es_backend.elastic_backend`, `anlp_nav.search_tools.build_search_tools`, `anlp_nav.levels.*` | Lab 04 |
| `anlp-agent` | `anlp_agent.catalog.Catalog` (статус `indexed`/`error`) | Lab 04 |

## Конфигурация

`Settings.lab_root` (env `ANLP_LAB_ROOT`) задаёт папку лабы; от неё считаются
`workspace_root`, `skills_dir`, `traces_dir`; `runtime_dir = runtime/<lab>`.
`settings_for_lab("<имя-папки>")` кэширует настройки по лабе.

## Freeze points (не менять после M0.5)

- Сигнатуры `anlp_core.agent.build_agent` и `anlp_agent.agent.build_organizer_agent`.
- Контракты `CatalogDocument` / `Excerpt` (см. [data-contracts.md](data-contracts.md)).
- Схема `settings_for_lab(lab_name)` и `Settings.lab_root`.
- Линейная цепочка зависимостей пакетов.
