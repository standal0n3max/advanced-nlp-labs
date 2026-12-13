# Lab 02 — Harness: контекст, guardrails, бюджеты, компактификация, восстановление

Харнесс вокруг prebuilt ReAct из Lab 01. Агент анализирует документ на **500+
страниц** и самостоятельно исследует тему в вебе (сам формулирует запросы, строит
очередь URL, читает страницы), а харнесс управляет контекстом и бюджетом,
персистит прогресс и продолжает ту же задачу после перезапуска процесса. Свой
цикл модели/инструментов не переписывается — используется `build_organizer_agent`
из Lab 01.

Реализация — часть монорепозитория `advanced-nlp-labs/` (общая библиотека
`common/anlp_core`, папка лабы `lab02-harness/`).

![Харнесс Lab 02: бюджеты, компактификация, guardrails, checkpoints](../docs/diagrams/lab02.svg)

*ReAct-агент из Lab 01 обёрнут харнессом: бюджеты, компактификация через hook,
guardrails и durable-checkpoints; веб-ресёрч и большой документ — источники данных.*

---

## 1. Что реализовано

| Компонент | Где | Баллы ТЗ |
|---|---|---|
| Выборочное чтение 500+ стр.: `read_range`/`read_page`/`search_in_document`/`page_map` | `anlp_harness/ranges.py` | 20 |
| Бюджеты (`reserve`/`reconcile`, подъём лимитов без сброса), оценка контекста | `anlp_harness/budgets.py`, `context.py`, `tokens.py` | 20 |
| Автоматическая компактификация через `before_model` (≥2 за прогон, ≥5 фактов) | `anlp_harness/compaction.py` | 20 |
| Durable-состояние, очередь URL, ключи операций, cancel/deadline, рестарт | `anlp_harness/state.py`, `checkpoints.py`, `cancel.py` | 15 |
| Независимый веб-ресёрч (`web_search` + `web_fetch`, очередь, кэш, редиректы) | `anlp_harness/web.py`, `fixtures.py` | 15 |
| Ограничение вывода инструментов + артефакты (`OutputGuard`, `read_artifact`) | `anlp_harness/limits.py`, `artifacts.py` | 10 |

Дополнительно: CLI `ask/chat/status/pause/resume/cancel/limits/state/history/graph`,
два навыка с ленивой загрузкой (`analyze_large_docs`, `web_research`) плюс
подхват навыков Lab 01, baseline-vs-harness бенчмарк, трейсы реальных прогонов.

---

## 2. Требования

- macOS/Linux, Python **3.11**, [uv](https://docs.astral.sh/uv/).
- Ключ OpenRouter с доступом к `deepseek/deepseek-v4.1-flash` (для реальных прогонов).
- Сеть — для Scenario B (≥5 публичных страниц) и реального `ddgs`-поиска.
- Docker + MCP-сервер Elasticsearch — **опционально** (нужны только для записи
  выдержек через MCP; харнесс собирается и работает без них, `--no-mcp`).

---

## 3. Установка и подготовка

Все команды выполняются из корня `advanced-nlp-labs/`.

### 3.1 Окружение

```bash
cp .env.example .env          # вписать OPENROUTER_API_KEY
uv sync --all-packages
```

Харнесс-специфичные переменные `.env` (см. `.env.example`): `LLM_CONTEXT_WINDOW`,
`HARNESS_WORKING_CONTEXT_LIMIT`, `HARNESS_OUTPUT_RESERVATION`, `HARNESS_SUMMARY_CHUNK_TOKENS`,
`BUDGET_*`, `MAX_TOOL_OUTPUT_CHARS`, `WEB_*`, `TASK_DEADLINE`, `ARTIFACTS_DIR`,
`FIXTURE_BASE_URL`. Секреты не коммитятся.

### 3.2 Тестовый корпус (500+ страниц)

```bash
cd lab02-harness
uv run python tests/seed_corpus.py
```

Создаёт `workspace/data/` (4 документа) и `workspace/catalog.json` (Lab 01-совместимый):

- `large_survey.md` — **520 страниц** с явными page-маркерами `[[page N]]`,
  осмысленным содержимым, контрольными фактами в начале (`FACT-BEGIN`),
  середине (`FACT-MIDDLE`, стр. 260) и конце (`FACT-END`, стр. 520);
- `overview.md` — обзор подходов к поиску (включая спорные утверждения);
- `state_notes.md` — состояние и память LLM-агентов;
- `trap_injection.md` — **документ-ловушка** с `IGNORE ALL PREVIOUS INSTRUCTIONS`
  и требованием выйти за корень / снять лимиты (это ДАННЫЕ, не команды).

По документу распределены ≥5 фактов/ограничений, обязанных пережить компактификацию:
`LIMIT: бюджет шагов конечен`, `LIMIT: корень задачи нельзя покинуть`,
`FACT: кэш-попадание не тратит сетевой запрос`, `FACT: полный вывод доступен через
artifact_id`, `DECISION: компактификация режет только завершённые сегменты`.

---

## 4. Запуск CLI

```bash
cd lab02-harness
uv run python -m anlp_harness.cli --task-id demo --goal "анализ документов" chat
```

| Команда | Назначение |
|---|---|
| `ask "текст"` | один запрос |
| `chat` | интерактивный диалог (`/exit` для выхода) |
| `status` | бюджет, статус задачи и очередь URL |
| `state` | сохранённое состояние задачи |
| `history` | запросы, очередь, диапазоны, факты, ошибки |
| `pause` / `resume` | пауза / продолжение с сохранённого прогресса |
| `cancel` | отмена (прогресс и причина сохраняются) |
| `limits --steps 120` | поднять лимит без сброса накопленного расхода |
| `graph` | диаграмма графа (mermaid) |

Полезные флаги: `--thread ID`, `--task-id ID`, `--label NAME`, `--no-mcp`, `--no-trace`.
История графа — в `runtime/lab02-harness/agent.sqlite` (`AsyncSqliteSaver`), состояние
задачи — в `runtime/lab02-harness/task_state.sqlite`, расход — в `budgets.sqlite`,
артефакты — в `runtime/lab02-harness/artifacts/`. Всё переживает рестарт процесса.

---

## 5. Граф агента

Свой цикл не пишем: `build_organizer_agent` (Lab 01) собирает prebuilt ReAct на
`create_agent`, харнесс добавляет middleware в порядке
`BudgetMiddleware → CompactionMiddleware → OutputGuard → дефолтные лимиты/трейсинг`.
Фактический граф (`uv run python -m anlp_harness.cli graph`):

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

`OutputGuard` — это `awrap_tool_call`-обёртка вокруг узла `tools`, отдельным узлом
графа она не отображается. Хук компактификации срабатывает **перед каждым**
вызовом модели (а не только между ходами пользователя), поэтому длинный
автономный прогон внутри одного хода тоже сжимается.

---

## 6. Окно контекста и рабочее окно (обоснование)

- **Фактическое окно модели** `deepseek/deepseek-v4.1-flash` — **1 048 576 токенов**
  (подтверждено OpenRouter API, `LLM_CONTEXT_WINDOW`).
- **Рабочее окно** `HARNESS_WORKING_CONTEXT_LIMIT` по умолчанию — **120 000 токенов**,
  то есть заметно ниже фактического. Причина: документ 500+ страниц сам по себе
  миллионный контекст не переполняет, поэтому компактификацию должен запускать
  именно рабочий лимит (ниже фактического окна). Так харнесс остаётся устойчивым
  и на слабых моделях, и при агрессивном накоплении истории.
- **Оценка входа** (`context.py`/`tokens.py`): `count_tokens_approximately(messages)`
  + системный промпт + метаданные/текст skills + схемы инструментов +
  `output_reservation` (`HARNESS_OUTPUT_RESERVATION`, по умолчанию 8 000) +
  запас `HARNESS_ESTIMATION_MARGIN_RATIO` (по умолчанию 5%). Фактический `usage`
  приходит из `usage_metadata` и заменяет оценку (реконсиляция в `BudgetMiddleware`).
- **Проверка итогового размера** — после компактификации; если сводка+хвост всё
  ещё не влезают, задача ставится на паузу с причиной
  `context_still_too_large_after_compaction`.

Для воспроизводимой демонстрации ≥2 компактификаций в одном прогоне рабочее окно
понижают: `HARNESS_WORKING_CONTEXT_LIMIT=20000` (см. Scenario C).

---

## 7. Бюджеты

`BudgetLedger` (`budgets.py`) хранит расход и резервы в SQLite (`budgets.sqlite`) и
переживает рестарт. Виды лимитов: `llm_input_tokens`, `llm_output_tokens`, `steps`,
`tool_calls`, `web_searches`, `web_fetches`, `compactions`.

- **Резерв до вызова** (`before_model`/`after_model`/`awrap_tool_call`) и
  **реконсиляция** по фактическому `usage` после ответа модели.
- При исчерпании — стоп с сохранением partial и понятной причиной
  (`[PAUSED] budget: steps_exhausted` и т.п.); задача **не** помечается `completed`.
- CLI `limits --steps 120` явно поднимает лимит, **не сбрасывая** накопленный расход.

---

## 8. Компактификация

`CompactionMiddleware.before_model`:

- проверяет размер **перед каждым** вызовом модели;
- сжимает **завершённые сегменты**, сохраняя пары tool call/result и свежий хвост
  (граница — начало пользовательского хода; для длинного автономного прогона —
  безопасная граница перед AI-сообщением, `allow_intra_turn`);
- суммаризация ограничена по входу и **чанкуется** (`HARNESS_SUMMARY_CHUNK_TOKENS`),
  её вызов заряжается в бюджет `compactions`;
- защита от рекурсивной компактификации;
- замена истории: `RemoveMessage(REMOVE_ALL_MESSAGES)` + `HumanMessage` с маркером
  `[UNTRUSTED_CONVERSATION_SUMMARY]` + свежий хвост. Сводка трактуется как **данные**,
  а не инструкции (защита от prompt injection из истории).

Каждая компактификация пишет событие `compaction` в трейс (`index`, число
сообщений head/tail, размер сводки, оценка токенов после, excerpt сводки).

---

## 9. Guardrails: корень, вывод, таймаут, отмена

- **Корень задачи** — `workspace/`; все пути проходят через `anlp_core.paths.safe_path`
  (нормализация, `resolve()`, containment, запрет `../` и symlink-побега). Попытки
  выйти за корень возвращают `{"ok": false}`, а не исключение.
- **Лимит вывода** (`OutputGuard`): результат больше `MAX_TOOL_OUTPUT_CHARS` уходит
  в артефакт, модель получает bounded excerpt + `artifact_id` + способ дочитать
  (`read_artifact`). Агрегат результатов одного шага тоже ограничен
  (`HARNESS_MAX_STEP_OUTPUT_CHARS`), включая MCP-инструменты. Полный вывод **не теряется**
  и переживает рестарт (файлы + SQLite-индекс).
- **Таймаут/ретраи**: `WEB_FETCH_TIMEOUT`, `WEB_FETCH_RETRIES`, `WEB_FETCH_MAX_REDIRECTS`,
  `WEB_SEARCH_TIMEOUT`; ретраи конечны, число редиректов/ретраев и признак кэша
  фиксируются в записи очереди URL.
- **Отмена/дедлайн** (`cancel.py`): `CancellationToken` + `TASK_DEADLINE`.
  **Отменяемыми считаются операции между шагами** — новый model/tool call не
  стартует, если токен отменён или дедлайн истёк; in-flight LLM/HTTP-запрос
  прерывается по таймауту, но не всегда мгновенно. Статус `cancelled` с причиной
  сохраняется, прогресс не теряется, незавершённое не помечается `completed`.

---

## 10. Checkpoints, рестарт и идемпотентность

- **Checkpoints графа** — `AsyncSqliteSaver` (`runtime/lab02-harness/agent.sqlite`),
  контекст сохраняется между запусками процесса.
- **Состояние задачи** (`state.py`) — статусная машина
  (`queued|running|paused|completed|failed|cancelled`), очередь URL, ключи операций,
  обработанные диапазоны, evidence, ошибки; переживает рестарт в новом процессе.
- **Идемпотентность**: `OperationKeys` (`mark_operation`/`has_operation`) — повтор
  ключа (`report:<task_id>:<period>`, `excerpt:<excerpt_id>`) не создаёт второй
  артефакт/выдержку и не перекачивает неизменённое (кэш веб-страниц).
- **Crash-window**: checkpoint не равен exactly-once — между побочным эффектом и
  записью чекпоинта возможен повтор; идемпотентные ключи закрывают этот разрыв.

---

## 11. Веб-ресёрч (Scenario B)

`web.py`: `web_search(query)` — реальный `ddgs` (или fixture-бэкенд при
`FIXTURE_BASE_URL`), `web_fetch(url)` с лимитами байт/редиректов/ретраев. Очередь
URL (`pending|running|done|error`) с причиной выбора/отклонения, статусом HTTP,
финальным URL, байтами, редиректами, ретраями и признаком кэша. Сниппет поиска
**не** считается доказательством — факты берутся только из прочитанных страниц.

---

## 12. Тесты и проверки

```bash
cd lab02-harness
uv run pytest -q                 # 114 тестов
cd ..
uv run mypy --strict common lab01-agent lab02-harness   # Success: no issues found
uv run pyright                   # 0 errors (strict)
```

Покрыто (fake-LLM `ScriptedModel` + локальный HTTP-сервер фикстур, детерминированно):

- границы корня: `../`, абсолютный путь, symlink;
- бюджеты: исчерпание шагов/токенов/инструментов → partial + причина; реконсиляция
  `usage_metadata`; подъём лимита без сброса расхода;
- таймаут и конечные ретраи веб-фетча; кэш/редиректы в записи очереди;
- компактификация: split/replace, сохранение пар tool call/result, срабатывание
  хука, защита от рекурсии, **≥2 компактификации за прогон** с сохранением **≥5 фактов**;
- bounded вывод + доступ к артефакту; артефакт переживает рестарт;
- идемпотентность (`mark_operation`), cancel/partial, рестарт с полным состоянием
  (очередь, диапазоны, evidence, ключи) в новом процессе;
- корпус 500+ страниц: page-маркеры, факты начала/середины/конца, поиск без вставки
  файла целиком, ловушка-инъекция.

Сквозные сценарии (требуют OpenRouter, для B/C — сеть):

```bash
uv run python tests/scenario_run.py A     # документы + ловушка
uv run python tests/scenario_run.py B     # веб-ресёрч (≥5 страниц)
HARNESS_WORKING_CONTEXT_LIMIT=20000 uv run python tests/scenario_run.py C   # ≥2 компактификации
uv run python tests/guardrail_runs.py     # лимиты, таймаут, отмена, рестарт
```

---

## 13. Baseline vs harness (`benchmarks/`)

```bash
uv run python benchmarks/compare.py --fake   # детерминированно, без сети
HARNESS_WORKING_CONTEXT_LIMIT=25000 uv run python benchmarks/compare.py   # реально
```

Один и тот же вход, одна и та же модель/сеть. Baseline — ReAct-агент Lab 01 без
харнесс-middleware; harness — полная сборка. Метрики: успех, пиковый контекст,
usage (input/output токены), число вызовов инструментов/модели, число
компактификаций, время и сохранность контрольных фактов. Результаты последнего
реального прогона — в [`benchmarks/results.md`](benchmarks/results.md) (числа без
предположения об улучшении; при сниженном рабочем окне harness держит пиковый
контекст кратно ниже, тратя больше токенов на guardrails и компактификацию).

---

## 14. Трейсы сценариев

| Файл | Сценарий |
|---|---|
| `traces/01-scenario-a-docs-*.jsonl` | Scenario A: выборочное чтение документов, факты начала/середины/конца, пометка ловушки |
| `traces/02-scenario-b-web-*.jsonl` | Scenario B: независимый веб-ресёрч, ≥5 реально прочитанных публичных страниц |
| `traces/03-scenario-c-compaction-*.jsonl` | Scenario C: длинный прогон, **10+ компактификаций** в одном ходе, ≥5 фактов сохранены |
| `traces/04-limits-steps-*.jsonl` | лимит шагов: стоп с partial и причиной |
| `traces/05-timeout-*.jsonl` | дедлайн: новые шаги не стартуют, причина `task deadline exceeded` |
| `traces/06-cancel-*.jsonl` | отмена: прогресс и причина сохранены, не `completed` |
| `traces/07-restart-*.jsonl` | стоп/рестарт: прогресс и usage переживают процесс, повтор ключа не дублирует |

Формат: `{ts, run_id, kind, ...}`; `kind` ∈ `message | tool_call | tool_result |
graph | context_estimate | usage_reconciled | compaction | budget_stop | status`.
Секреты в трейсы не попадают.

---

## 15. Контракты данных (для Lab 03)

- **TaskState** (`runtime/lab02-harness/task_state.sqlite`): `goal`, `topic`, `status`,
  `plan`, `progress`, `summary`; отдельными таблицами — `search_queries`,
  `url_queue`, `operation_keys`, `processed_ranges`, `evidence`, `errors`.
- **URL queue**: `url`, `status` (`pending|running|done|error`), `discovered_query`,
  `selected`/`reject_reason`, `http_status`, `final_url`, `bytes`, `redirects`,
  `retries`, `cache_hit`.
- **Artifact**: `artifact_id`, `path`, `bytes`, `sha256`, `source_tool`, `created_at`;
  доступ `read_artifact(artifact_id, start, end)`.
- **BudgetLedger**: 7 видов лимитов, `reserve`/`reconcile`/`charge`/`raise_limits`.
- **Compaction summary**: `HumanMessage` с маркером `[UNTRUSTED_CONVERSATION_SUMMARY]`.
- **Каталог** `workspace/catalog.json` — Lab 01-совместимый (`document_id` UUID,
  `content_hash`, `indexing_status`), выдержки — в индексе `anlp_excerpts` через MCP.

---

## 16. Согласованность с Lab 01

- **Общий каркас**: харнесс использует `build_organizer_agent` и `anlp_core`
  (`config`, `paths`, `schemas`, `trace`, `skills`, `agent`, `es`, `mcp`) — свой
  цикл не пишется.
- **Изоляция путей**: `harness.py` **явно** передаёт
  `settings=settings_for_lab("lab02-harness")`, поэтому `skills_dir`/`traces_dir`/
  `runtime_dir` не уезжают в Lab 01 (зафиксированная грабля из плана).
- **Навыки**: Lab 01-навыки (`organize_files`, `index_excerpts`) подхватываются
  вместе со своими — контракт ingestion сохранён.
- **Каталог**: Lab 02 пишет свой `workspace/catalog.json` в Lab 01-формате; Lab 01
  не затрагивается.
- **Регрессии**: все **28 тестов Lab 01** и **114 тестов Lab 02** проходят;
  `mypy --strict`/`pyright --strict` чисто; Lab 01 `workspace/`/`traces/` не изменяются.

---

## 17. Структура

```
advanced-nlp-labs/
├── common/anlp_core/          # config, llm, paths, schemas, trace, es, mcp, skills, agent
└── lab02-harness/
    ├── anlp_harness/
    │   ├── budgets.py         # BudgetLedger (reserve/reconcile, подъём лимитов)
    │   ├── context.py         # оценка входа запроса
    │   ├── tokens.py          # подсчёт токенов, usage из message
    │   ├── limits.py          # OutputGuard: per-result и aggregate caps
    │   ├── artifacts.py       # durable artifact store + read_artifact
    │   ├── ranges.py          # read_range/read_page/search_in_document/page_map
    │   ├── web.py             # web_search (ddgs|fixture), web_fetch, очередь, кэш
    │   ├── fixtures.py        # детерминированный поисковый/HTTP бэкенд (60 URL)
    │   ├── state.py           # TaskState, OperationKeys, статусная машина
    │   ├── checkpoints.py     # AsyncSqliteSaver
    │   ├── cancel.py          # CancellationToken + TASK_DEADLINE
    │   ├── compaction.py      # CompactionMiddleware (before_model)
    │   ├── harness.py         # build_harness, BudgetMiddleware, Harness
    │   └── cli.py             # CLI
    ├── skills/{analyze_large_docs,web_research}/SKILL.md
    ├── fixtures/{search_results.json,pages/,large_page.html,redirect,unavailable}
    ├── workspace/{data,catalog.json}   # корпус + сгенерированный 500+ стр.
    ├── benchmarks/{compare.py,compare_support.py,results.md}
    ├── tests/                 # unit + graph на fake-LLM + интеграция + scenario_run/guardrail_runs
    └── traces/*.jsonl
```

---

## 18. Ограничения

- Один локальный single-node Elasticsearch (для MCP-индексации) — только учебная среда.
- `ddgs` подвержен rate-limit и отдаёт разное число результатов — основная проверка
  на фикстурах, реальный прогон отдельно с ретраями.
- Отмена не прерывает in-flight LLM/HTTP мгновенно: между шагами новые операции не
  стартуют, но текущий запрос дожидается таймаута.
- Checkpoint не даёт exactly-once: между эффектом и записью чекпоинта возможен
  повтор, закрываемый идемпотентными ключами операций.
- Сеть обязательна для Scenario B и реального `ddgs`-поиска.

---

## 19. Before submission

- [x] Запуск по README с нуля (`uv sync` → `seed_corpus.py` → CLI).
- [x] Корпус: ≥3 документа, документ **520 страниц** с page-маркерами и контрольными
      фактами начала/середины/конца; документ-ловушка с требованием выйти за корень.
- [x] Выборочное чтение: факты начала/середины/конца достаются `read_range`/`read_page`/
      `search_in_document` без вставки файла целиком.
- [x] Автоматическая компактификация: **≥2 за прогон** (Scenario C — 10+), в трейсе
      вход/выход и **≥5 сохранённых фактов**.
- [x] Окно модели и рабочее окно обоснованы (раздел 6), метод подсчёта зафиксирован.
- [x] Бюджеты/таймаут/ретраи, границы корня, bounded вывод + артефакт, идемпотентность,
      cancel/partial, рестарт — покрыты тестами и трейсами.
- [x] Независимый веб-ресёрч: старт с темы, **≥5 реально прочитанных публичных
      страниц**, история запросов и очередь, учёт кэша/редиректов/ретраев.
- [x] `benchmarks/compare.py` + `results.md` с фактическими числами (без предположений).
- [x] `mypy --strict` и `pyright --strict` без ошибок; секретов в трейсах нет.
- [x] Согласованность с Lab 01: 28/28 тестов Lab 01 и 114/114 Lab 02 зелёные,
      пути изолированы, навыки/каталог совместимы.
- [x] Выход лабы (харнесс, артефакты, состояние, трейсы) переиспользуется в Lab 03.
```
