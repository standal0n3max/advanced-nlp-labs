# Архитектура `advanced-nlp-labs`

Монорепозиторий четырёх последовательных лабораторных «Agent Systems Engineering».
Плоские каталоги `lab01-agent … lab04-temporal` + общий фундамент `common/anlp_core`.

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
        Nav[L0/L1/L2 + 6 search tools + subagents]
    end
    subgraph L4[lab04-temporal: anlp-temporal]
        Temporal[workflows/activities/schedules]
    end
    Common --> L1 --> L2 --> L3 --> L4
```

Зависимости строго линейные: `anlp-core` → `anlp-agent` → `anlp-harness` →
`anlp-nav` → `anlp-temporal`. Каждая лаба самодостаточна для сдачи (свой
README/CLI/tests/traces) и переиспользует предыдущую через публичные точки входа.

## Публичные точки переиспользования

| Пакет | Точка входа | Кто использует |
|---|---|---|
| `anlp-core` | `config.settings_for_lab`, `llm.build_chat_model`/`build_embeddings`, `es.ensure_index`, `mcp.load_mcp_tools`, `skills.*`, `agent.build_agent` | все лабы |
| `anlp-agent` | `anlp_agent.agent.build_organizer_agent` | Lab 02, Lab 03 |
| `anlp-harness` | `anlp_harness.harness.*` (сборка харнесса, checkpoints) | Lab 03, Lab 04 |

## Конфигурация

`Settings.lab_root` (env `ANLP_LAB_ROOT`) задаёт папку лабы; от неё считаются
`workspace_root`, `skills_dir`, `traces_dir`; `runtime_dir = runtime/<lab>`.
`settings_for_lab("<имя-папки>")` кэширует настройки по лабе.

## Freeze points (не менять после M0.5)

- Сигнатуры `anlp_core.agent.build_agent` и `anlp_agent.agent.build_organizer_agent`.
- Контракты `CatalogDocument` / `Excerpt` (см. [data-contracts.md](data-contracts.md)).
- Схема `settings_for_lab(lab_name)` и `Settings.lab_root`.
- Линейная цепочка зависимостей пакетов.
