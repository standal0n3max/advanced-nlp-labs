# Lab 04 — Temporal: авто-ингест и отчёты по темам

Поверх Lab 01–03 (`anlp-core → anlp-agent → anlp-harness → anlp-nav`) лаба добавляет
**две** автоматизации средствами Temporal, не строя новый ReAct-цикл, планировщик или
очередь:

- **Task 1 — авто-ингест:** детектор замечает завершённые новые файлы в
  `workspace/input/` и **сам** запускает Temporal Workflow, который вызывает
  ingestion-агент Lab 03 (`anlp_nav.ingest.run_ingestion`);
- **Task 2 — периодические отчёты по темам:** Temporal Schedule запускает Workflow
  анализа тем; на старте он замораживает список документов из L0, читает L1/L2 через
  харнесс и публикует **отдельный документ-отчёт на L0**
  (`workspace/data/_reports/topics_<period>.md` + индекс `anlp_l0_reports` +
  `_reports/index.json`).

Пакет — `anlp-temporal`, папка лабы `lab04-temporal/`, общая библиотека
`common/anlp_core`. Реализация ведётся прогонами (см. «Статус реализации»).

![Автоматизация Lab 04: детектор → Workflow → ингест; Schedule → отчёт по темам](../docs/diagrams/lab04.svg)

*Две цепочки Temporal: детектор запускает `IngestWorkflow` (Task 1), а Schedule —
`TopicReportWorkflow` (Task 2). Идемпотентность держат Temporal-политики и durable-ключи.*

---

## 1. Требования

- macOS/Linux, Python **3.11**, [uv](https://docs.astral.sh/uv/).
- **Temporal CLI** (локальный dev-server) — обязателен для Task 1/2.
- Ключ OpenRouter с доступом к чат-модели и модели эмбеддингов (реальные прогоны).
- **Docker + Elasticsearch** — L0/L1/L2 и отчёт живут в ES.

### 1.1 Установка Temporal CLI

CLI даёт локальный dev-server (in-memory + Web UI на `http://localhost:8233`).

```bash
# macOS (Homebrew)
brew install temporal

# Linux/macOS без brew — бинарь с temporal.io
curl -sSf https://temporal.download/cli.sh | sh
export PATH="$HOME/.temporalio/bin:$PATH"   # добавьте в ~/.zshrc
```

Проверка:

```bash
temporal --version
```

### 1.2 Запуск dev-server

```bash
temporal server start-dev          # gRPC :7233, Web UI :8233
```

Флаги полезны для чистого прогона: `temporal server start-dev --db-filename temporal.db`
(история переживёт перезапуск; по умолчанию in-memory теряет историю).

### 1.3 Fallback без CLI (Docker)

Если CLI поставить нельзя, поднимаем тот же dev-сервер контейнером:

```bash
docker run --rm -p 7233:7233 -p 8233:8233 temporalio/auto-setup:latest
```

Порты совпадают с дефолтами `TEMPORAL_ADDRESS=localhost:7233`. `docker-compose.yml`
проекта **не** меняется.

---

## 2. Установка и подготовка

Все команды — из корня `advanced-nlp-labs/`.

```bash
cp .env.example .env          # вписать OPENROUTER_API_KEY
uv sync --all-packages
```

Lab 04-специфичные переменные `.env` (см. `.env.example`): `TEMPORAL_ADDRESS`,
`TEMPORAL_NAMESPACE`, `TEMPORAL_TASK_QUEUE`, `TEMPORAL_INGEST_INTERVAL_SECONDS`,
`TEMPORAL_STABILITY_SECONDS`, `TEMPORAL_REPORT_INTERVAL_SECONDS`,
`TEMPORAL_SCHEDULE_ID`, `TEMPORAL_ACTIVITY_MAX_ATTEMPTS`,
`TEMPORAL_HEARTBEAT_SECONDS`, `LAB04_INDEX_REPORTS`, `LAB04_REPORTS_DIR`,
`LAB04_FAIL_ANALYZE_ONCE`. Секреты не коммитятся.

> **Изоляция путей.** Все настройки берутся через
> `settings_for_lab("lab04-temporal")` (композиция `TemporalSettings`), поэтому
> `skills_dir`/`traces_dir`/`runtime_dir` указывают на папку Lab 04, а не на Lab 01
> (грабля Lab 02).

---

## 3. Статус реализации

| Прогон | Содержание | Статус |
|---|---|---|
| **1** | Каркас пакета (M0) + детектор новых файлов (M1) | **готово** |
| **2** | Task 1: `IngestWorkflow` + `ingest_activity` + Worker/Client (M2) | **готово** |
| **3** | Task 2: `TopicReportWorkflow` + Schedule + отчёты (M3) | **готово** |
| **4** | Реальные прогоны, трейсы, данные, README (M4) | **готово** |

Реальные прогоны M4 выполнены на dev-server (Temporal CLI из кэша SDK) + Worker +
Elasticsearch + OpenRouter (`baai/bge-m3`, dim 1024): авто-ингест 3 батчей, 5 отчётов
по темам, рестарт Worker в середине анализа, failure/retry без дубля и рост корпуса.
Полный отчёт — §8.

---

## 4. Детектор новых файлов (M1)

Детерминированное ядро Task 1, работающее **вне** Temporal. Алгоритм:

1. периодический скан `workspace/input/` рекурсивно (только `.md`/`.txt`);
2. **проверка стабильности** — размер и mtime неизменны в течение
   `TEMPORAL_STABILITY_SECONDS` (файлы `.tmp`/`.part`/`~`/скрытые пропускаются —
   эвристика temp-rename);
3. сборка batch из новых стабильных файлов и **детерминированный** `batch_id`
   (SHA-1 от отсортированного набора относительных путей);
4. **чтение** durable-ключа `StateStore.has_operation("ingest:<batch_id>")` —
   уже обработанное пропускается.

**Детектор не ставит durable-ключи.** Ключ `ingest:<batch_id>` ставит **Activity
после** успешной записи L0/L1/L2 (M2). Иначе падение Workflow потеряло бы файл:
детектор счёл бы батч обработанным, хотя ингест не завершился (ТЗ:523 «No lost files»).

**Rescan-on-restart:** ключи и наблюдения не держатся только в памяти. Ключи живут в
SQLite (`runtime/lab04-temporal/task_state.sqlite`), поэтому после падения детектор
снова видит необработанные файлы (ключа ещё нет) и запускает ингест заново. Если ключ
поставлен — повторный запуск пропускается.

### CLI

```bash
uv run anlp-temporal detect-once                 # один проход (для тестов/демо)
uv run anlp-temporal detect-watch                # цикл (Ctrl+C для выхода)
uv run anlp-temporal detect-watch --interval 2   # свой интервал скана
```

Пример вывода `detect-once`:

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

## 5. Workflow авто-ингеста (M2, Task 1)

Task 1 целиком — цепочка «детектор → Temporal Workflow → Activity → ingestion Lab 03»:

```
detect.py (скан + стабильность + чтение durable-ключа)
  → client.start_ingest(id="ingest-<batch_id>", USE_EXISTING + REJECT_DUPLICATE)
    → IngestWorkflow (workflows.py, только temporalio + contracts)
      → ingest_activity (activities.py, весь I/O)
        → anlp_nav.ingest.run_ingestion (Lab 03) → L0/L1/L2 в ES
        → catalog.json: indexed/error
        → durable-ключ ingest:<batch_id> (после успеха)
```

- **`workflows.py`** — `IngestWorkflow`: вызывает Activity **по имени-строке**
  (`INGEST_ACTIVITY_NAME`), чтобы не импортировать `activities.py` в sandbox. Политика
  Activity (`maximum_attempts`, `heartbeat_seconds`, `start_to_close_seconds`) приходит
  в `IngestRequest.policy` (Workflow детерминирован и не читает окружение).
- **`activities.py`** — `ingest_activity`: разрешает папку (`safe_path`), **организует**
  файлы `input → data` (конфликт имён → суффикс `-N`), запускает `run_ingestion` Lab 03
  (путь **относительно** workspace) с `settings=settings_for_lab("lab04-temporal")` и
  `thread_id=f"ingest:{batch_id}"`, регистрирует файлы в `catalog.json` со статусом
  `indexed`/`error` (ТЗ:493), **в конце** ставит durable-ключ `ingest:<batch_id>` и
  периодически шлёт `activity.heartbeat()`. Тяжёлый runner ингеста заменяем через
  `set_ingest_runner` (тесты — без LLM/ES).
- **`worker.py`** — `Worker(task_queue=…, workflows=[IngestWorkflow],
  activities=[ingest_activity], activity_executor=ThreadPoolExecutor(...),
  max_concurrent_activities=1–2)`. Лимит параллелизма — общий SQLite
  (чекпоинтер/`StateStore`) ловит lock (грабля Lab 02/03).
- **`client.py`** — `connect_temporal` (pydantic-конвертер) и `start_ingest`:
  `id=f"ingest-<batch_id>"`, `id_conflict_policy=USE_EXISTING`,
  `id_reuse_policy=REJECT_DUPLICATE`.

### Двухуровневая идемпотентность

1. **Temporal ID** (первичный дедуп): повторный сигнал при *running* run переиспользует
   его (`USE_EXISTING`); после *закрытого успешного* run новый старт отклоняется
   (`REJECT_DUPLICATE`) — второго документа не будет.
2. **Durable-ключ** `ingest:<batch_id>` в `StateStore` (ставит Activity **после**
   успешной записи L0/L1/L2 и статуса). Повторное событие видит ключ и пропускает батч.

**Закрытый упавший run** `USE_EXISTING`/`REJECT_DUPLICATE` не переигрывают: ключ не
поставлен, поэтому файлы остаются во входе/корпусе и **rescan детектора** подхватывает
батч заново (ТЗ:523 «No lost files»).

### CLI

```bash
uv run anlp-temporal worker                        # Worker до Ctrl+C
uv run anlp-temporal start-ingest --folder workspace/input   # ручной запуск (демо)
```

`start-ingest` собирает batch готовых файлов папки (принимает и `input`, и
`workspace/input`), пропускает батч при установленном durable-ключе и иначе стартует
`IngestWorkflow` с дедупом, дожидаясь `IngestSummary`.

### Контракты данных (M0/M2)

`anlp_temporal/contracts.py` — pydantic-модели входа/выхода Workflow, **sandbox-safe**
(импортируют только `pydantic`; никаких `langchain`/`elasticsearch`/`anlp_*`), потому
что их читают и `workflows.py` в sandbox Temporal, и `activities.py`:

- `IngestRequest` = `{folder, batch_id, policy}`;
  `ActivityPolicy` = `{maximum_attempts, heartbeat_seconds, start_to_close_seconds}`;
  `IngestSummary` = `{documents, fragments, batch_id, status}`;
- `ReportRef` = `{report_id, path, period, documents_covered, documents_total, status}`
  (текст отчёта — в файле, не в Temporal history).

Durable-ключи: `ingest:<batch_id>` (Task 1), `report:<period>` (Task 2) — помощники
`ingest_batch_key` / `report_period_key`. `STATE_TASK_ID = "lab04-temporal"` —
общий `task_id`: детектор читает ключ, Activity ставит его с тем же `task_id`.

---

## 6. Schedule и отчёты по темам (M3, Task 2)

Task 2 — цепочка «Temporal Schedule → Workflow анализа тем → публикация отчёта на L0»:

```
Schedule (schedules.py, interval, overlap=SKIP)
  → TopicReportWorkflow (workflows.py, только temporalio + contracts)
      period = request.period or workflow.now()  (детерминированный fallback)
    → freeze_scope_activity  (reports.py: список document_id из L0 anlp_l0)
    → analyze_activity       (Lab 03 main agent в харнессе Lab 02; черновик → файл)
    → publish_report_activity (reports.py: файл + anlp_l0_reports + _reports/index.json)
        → durable-ключ report:<period> (после успешной публикации)
```

- **`reports.py`** — `freeze_scope()` (заморозка `document_id` из L0 через
  `elastic_backend` Lab 03), `publish_report(...)` (файл
  `workspace/data/_reports/topics_<period>.md`, upsert в `anlp_l0_reports` по
  `report_id = sha1(period)`, обновление `_reports/index.json` с историей и `latest`),
  `reports_list()` / `reports_open()`.
- **`bootstrap_es.py`** — mapping `anlp_l0_reports` через `anlp_core.es.ensure_index`
  (идемпотентно; векторов нет — отчёт открывается по `report_id`).
- **`prompt.py`** — системный промпт **corpus-level cross-document review**: обойти L1
  всех документов scope, объединить связанные темы, подтвердить по L2
  (`document_id`/`fragment_id`), пометить непрочитанные/`partial`, блок `DATA_SAFETY`.
- **`activities.py`** — `freeze_scope_activity`, `analyze_activity` (собирает
  `NavStack` + `build_main_agent` Lab 03 внутри `build_harness` Lab 02,
  `settings=settings_for_lab("lab04-temporal")`, `thread_id=f"report:{period}"`,
  периодический `activity.heartbeat()`, пишет markdown-черновик в файл и возвращает
  лёгкий `ReportDraft`), `publish_report_activity` (ставит durable-ключ после
  публикации). Тестовый хук `LAB04_FAIL_ANALYZE_ONCE=1` — воспроизводимый трейс
  «Activity failed → retry → `partial` без дубля отчёта».
- **`workflows.py`** — `TopicReportWorkflow`: `period` — входной аргумент; при пустом
  периоде — детерминированный `workflow.now().strftime("%Y-%m-%dT%H:%M")` (не
  `datetime.now()`). Импорты — только `temporalio` + `contracts`.
- **`activities.py` — сборка харнесса анализа (`_build_report_harness`).** Lab 03
  `build_main_agent` использует общий `main_prompt()` («ответь на вопрос»), а Task 2 —
  это **обзор корпуса**. Поэтому анализ собирает харнесс Lab 02 **напрямую**:
  поисковые инструменты Lab 03 (`build_search_tools`) + наш `topic_review_prompt`.
  Делегирование не подключаем — обзор идёт одним агентом, чтобы покрытие scope было
  наблюдаемым (а не спрятанным во вложенных прогонах). `include_mcp=False`.
- **Покрытие — из трейса (`coverage_from_trace`).** Компактификация сворачивает
  ранние сообщения, поэтому финальный список сообщений теряет часть ссылок на
  `document_id` (реальный прогон давал 1/15 при прочитанных 15 L1). Покрытие берём из
  `tool_result`-событий JSONL-трейса прогона: он фиксирует каждый результат инструмента.
- **`schedules.py`** — `create_schedule(TEMPORAL_SCHEDULE_ID, Schedule(...))`
  **позиционно**, `ScheduleSpec(intervals=[ScheduleIntervalSpec(every=...)])`,
  `SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP)`; `list_schedules`,
  `trigger_schedule`, `pause_schedule` (`ScheduleHandle.pause`), `stop_schedule`
  (`ScheduleHandle.delete`).

### Почему отчёт — отдельный индекс, а не `anlp_l0`

Отчёт **не** кладём в `anlp_l0`: он стал бы входным документом анализа и нарушил бы
ТЗ Lab 04:509 («отчёты исключены из входных данных»). Вместо этого —
`anlp_l0_reports` + `_reports/index.json` («entry in corpus structure», ТЗ:536), а
ингест дополнительно исключает `_reports/` аддитивным `exclude_dirs=("_reports",)`.
Анализ читает scope из `anlp_l0`, где отчётов нет.

### Двухуровневая идемпотентность отчёта

1. **`report_id = sha1(period)`** — `_id` записи в `anlp_l0_reports` и ключ в
   `_reports/index.json`: повтор публикации перезаписывает ту же запись.
2. **Durable-ключ `report:<period>`** в `StateStore` — ставится `publish_report_activity`
   **после** успешной записи файла + индекса + `index.json`.

`LAB04_FAIL_ANALYZE_ONCE` даёт один ретрай `analyze_activity`; публикация всё равно
одна (ключ и `report_id` не дают дубля).

### CLI

```bash
uv run python -m anlp_temporal.bootstrap_es            # создать anlp_l0_reports
uv run anlp-temporal schedule-create --interval 60     # расписание отчётов
uv run anlp-temporal schedule-trigger                  # немедленный прогон (демо)
uv run anlp-temporal schedule-list                     # id, интервал, пауза
uv run anlp-temporal reports                           # реестр _reports/index.json
uv run anlp-temporal reports-open <report_id>          # markdown отчёта
uv run anlp-temporal status                            # отчёты + расписания
uv run anlp-temporal schedule-pause && uv run anlp-temporal schedule-stop
```

> Период отчёта формируется при срабатывании (`workflow.now()`), поэтому
> `schedule-trigger` в разные минуты даёт разные отчёты, а повторный триггер в ту же
> минуту переиспользует run (дедуп по `report_id`/`report:<period>`).

---

## 7. Тесты и проверка

```bash
uv sync --all-packages
uv run pytest lab04-temporal -q     # 112 passed
uv run mypy --strict common lab01-agent lab02-harness lab03-navigation lab04-temporal
uv run pyright
```

Детерминированные тесты (без LLM и сети) покрывают:

- **M1 (детектор):** фильтрацию файлов (расширения/временные имена), окно стабильности
  и его перезапуск при изменении, `batch_id` (детерминизм и зависимость от набора),
  дедуп по durable-ключу, rescan-on-restart (с ключом и без), CLI-парсер и вывод
  `detect-once`;
- **M2 (Activity):** организацию `input → data` и конфликт имён, `safe_path` (побег
  отклоняется), идемпотентную регистрацию каталога, статус `indexed`/`error` и
  постановку durable-ключа **только** после успеха, `heartbeat` (`ActivityEnvironment`);
- **M2 (Workflow/Client/Worker):** реальный локальный dev-server
  (`WorkflowEnvironment.start_local`, pydantic-конвертер) — успешный прогон, ретраи
  Activity, дедуп `USE_EXISTING` (running) и `REJECT_DUPLICATE` (закрытый успешный),
  rescan после упавшего run, `start-ingest`;
- **M2 (интеграция):** сквозной путь Activity с реальным `ingest_folder` Lab 03
  (fake ES + детерминированные эмбеддинги, без LLM/MCP) — L0/L1/L2 по стабильным `_id`,
  идемпотентность повторного ингеста;
- **M3 (отчёты):** `freeze_scope` (порядок/хэш), `publish_report` (файл + индекс +
  реестр, идемпотентность по `report_id`, история/`latest`), `reports_list`/`reports_open`,
  mapping `anlp_l0_reports` и идемпотентный bootstrap, промпт (corpus-level, `DATA_SAFETY`);
- **M3 (Activity):** `freeze_scope_activity`/`analyze_activity` (черновик в файле,
  лёгкий `ReportDraft`), `LAB04_FAIL_ANALYZE_ONCE` (падает один раз, затем проходит),
  `publish_report_activity` (durable-ключ после публикации);
- **M3 (Workflow/Schedule/Client):** реальный dev-server — публикация отчёта
  (`completed`), `partial` при `LAB04_FAIL_ANALYZE_ONCE` без дубля, детерминированный
  fallback периода, жизненный цикл Schedule (create/list/trigger/pause/stop);
- **sandbox-safety:** `contracts` и `workflows` не тянут `langchain`/`elasticsearch`/
  `anlp_*` (проверка в чистом подпроцессе).
- **M4 (`test_auto_ingest_and_coverage.py`):** `run_detect_watch` **сам** стартует
  `IngestWorkflow` на стабильный batch (реальный `WorkflowEnvironment`) и пропускает
  уже обработанный батч по durable-ключу; `coverage_from_trace` собирает `document_id`
  из `tool_result`-событий (и не падает на отсутствующем трейсе); `topic_review_prompt`
  содержит период/размер scope/`DATA_SAFETY`; `run_analysis` считает покрытие по
  трейсу и ставит `completed` при полном scope; `should_fail_once` — один раз на период
  (durable-счётчик `analyze-fail:<period>`).

> **Пакет тестов назван `lab04_tests`, а не `tests`.** План предлагал
> `tests/__init__.py`, чтобы избежать граблей Lab 03 (`Duplicate module named
> "conftest"`), но при общем `mypy_path` имя `tests` конфликтует с уже существующим
> пакетом `tests` в Lab 03 (`Duplicate module named "tests"`). Уникальное имя пакета
> убирает коллизию и позволяет mypy/pyright реально проверять тесты Lab 04.

---

## 8. Реальные прогоны (M4): данные, трейсы, verification-сценарии

Прогон M4 — на **dev-server** (Temporal CLI 1.10.2 из кэша SDK; `temporal` в `PATH`
нет — README даёт `brew install`/docker-fallback), Worker + Elasticsearch
(`docker compose`, health `yellow`) + OpenRouter (`baai/bge-m3`, dim 1024).

### 8.1 Данные

- Корпус сгенерирован детерминированно: `uv run python lab04-temporal/seed_lab04_corpus.py`
  (`seed_lab04_corpus.py`) — **12 документов** в 4 темах (`agents`, `reliability`,
  `search`, `storage`) + Lab 01-совместимые `workspace/manifest.json` и
  `workspace/catalog.json`. Формат совместим с `lab03-navigation/tests/seed_corpus.py`
  (`build_corpus_levels`), поэтому `document_id`/`fragment_id` детерминированы.
- `workspace/input/` — 2 файла для авто-ингеста (`inverted-index.md`,
  `agents/agent-delegation.md`) и файл новой темы (`tracing.md`, тема «Наблюдаемость»)
  для следующего периода. `_reports/` на старте пуста.
- **Итоговый корпус — 16 документов / 119 фрагментов** (12 базовых + `tracing.md` +
  `caching.md` + root `inverted-index.md` + `agents/agent-delegation.md`). `catalog.json`
  и `manifest.json` перегенерированы по финальному корпусу; `_reports/` в каталог
  не попадает (аддитивный `exclude_dirs`).

### 8.2 Авто-ингест (Task 1, без ручной команды)

```
detect-watch → start_ingest → IngestWorkflow → ingest_activity → run_ingestion (Lab 03)
```

| Bаtch | Файлы | `Workflow ID` | `Run ID` | Result | Traces |
|---|---|---|---|---|---|
| `9b859389e0a83fd8` | 14 (базовый корпус + 2) | `ingest-9b859389e0a83fd8` | `01a26ce2-8383-76ed-…` | `{documents:14, fragments:109}` | `ingest-9b859389e0a83fd8-0dd3e1….jsonl` |
| `b9181175cf4fa5ff` | 1 (`tracing.md`) | `ingest-b9181175cf4fa5ff` | `01a26ce5-086b-7622-…` | `{documents:15, fragments:114}` | `ingest-b9181175cf4fa5ff-bdd2f3….jsonl` |
| `810a2cfd36e1752e` | 1 (`caching.md`) | `ingest-810a2cfd36e1752e` | `01a26ced-eb11-7b7d-…` | `{documents:16, fragments:119}` | `ingest-810a2cfd36e1752e-2d1342….jsonl` |

- Детектор `detect-watch` **сам** стартует `IngestWorkflow` на стабильный batch
  (`action: "ingest"`) — ручной `start-ingest` не нужен (это и есть «automatic
  ingestion»). Все три Workflow — `COMPLETED`, `HistoryLength 11`, `Activity attempts = 1`.
- ES после ингеста: `anlp_l0` 15→16, `anlp_l1`, `anlp_l2` — по финальному корпусу;
  `catalog.json` — все записи `indexed`.

### 8.3 ≥2 Schedule-прогона → отдельные отчёты на L0 (Task 2)

| Период | `Workflow ID` | Result | Файл |
|---|---|---|---|
| `2026-12-13T00:55` | `anlp-topic-report-run-2026-12-13T00:55:02Z` | 15/15, `completed` | `_reports/topics_2026-12-13T00:55.md` |
| `2026-12-13T00:56` | `anlp-topic-report-run-2026-12-13T00:56:02Z` | 15/15, `completed` | `_reports/topics_2026-12-13T00:56.md` |
| `2026-12-13T00:58` | `anlp-topic-report-run-2026-12-13T00:58:03Z` | 15/15, `completed` | `_reports/topics_2026-12-13T00:58.md` |
| `2026-12-13T01:00` | `anlp-topic-report-run-2026-12-13T01:00:00Z` | 15/15, `completed` | `_reports/topics_2026-12-13T01:00.md` |
| `2026-12-13T01:04` | `anlp-topic-report-run-2026-12-13T01:04:46Z` | **16/16**, `completed` | `_reports/topics_2026-12-13T01:04.md` |

- Каждый прогон даёт **ровно один** отчёт: markdown-файл + запись в `anlp_l0_reports`
  (`_id = report_id = sha1(period)`) + запись в `_reports/index.json` (история +
  `latest`). Workflow — `COMPLETED`, `HistoryLength 23`, три Activity
  (`freeze_scope` → `analyze` → `publish_report`), результат — лёгкий `ReportRef`
  (крупный текст — в файле).
- Отчёты открываются «с L0»: `uv run anlp-temporal reports-open <report_id>` печатает
  markdown из реестра. `_reports/` исключена из входных данных анализа
  (`run_ingestion(exclude_dirs=("_reports",))`, `register_corpus` — тоже).

### 8.4 Рестарт Worker в середине обработки (без потерь/дублей)

Во время анализа `2026-12-13T00:58` Worker был остановлен и запущен заново. История
Workflow показывает `Activity attempts = [1, 2, 1]`: `analyze_activity` упала по
`heartbeat timeout` (Worker не отбивал heartbeat), Temporal переиграл Activity, новый
Worker **продолжил сохранённую harness-задачу** (`thread_id=f"report:<period>"`,
чекпоинтер `AsyncSqliteSaver`), и отчёт опубликован **один раз**. Два трейса одного
периода (`report-2026-12-13T00:58-00d9f282….jsonl` — оборванный, 46 записей;
`report-2026-12-13T00:58-c13cefa7….jsonl` — продолжение, 142 записи) фиксируют
прерывание и продолжение. `heartbeat_timeout` + периодический `activity.heartbeat()`
дают быстрый перезапуск без ожидания `start_to_close_timeout`.

### 8.5 Failure/limit → retry без дубля отчёта

Хук `LAB04_FAIL_ANALYZE_ONCE=1` (счётчик — durable-ключ `analyze-fail:<period>`):

- прогон `2026-12-13T01:00`: `analyze_activity` `attempt 1` упала с
  `lastFailure = "LAB04_FAIL_ANALYZE_ONCE: анализ 2026-12-13T01:00 падает один раз"`,
  `attempt 2` — успех; Workflow `COMPLETED`, статус отчёта `completed`.
- **Дубля нет:** `_reports/index.json` содержит **ровно одну** запись `2026-12-13T01:00`
  (проверено), запись в `anlp_l0_reports` — по тому же `report_id`, durable-ключ
  `report:<period>` поставлен после успешной публикации.
- `Activity attempts = [1, 2, 1]` видно в `temporal workflow describe`/`show`.

### 8.6 Рост корпуса

1. В `workspace/input/` положен файл **новой темы** (`tracing.md`, «Наблюдаемость»).
2. `detect-watch` **автоматически** его ингестировал (`ingest-b9181175cf4fa5ff`,
   `documents: 15`).
3. Отчёт `2026-12-13T00:56` уже покрыл новую тему «Наблюдаемость: трейсинг»
   (15/15).
4. Затем добавлен `caching.md` (тема «Кэширование») → авто-ингест
   (`ingest-810a2cfd36e1752e`, `documents: 16`) → отчёт `2026-12-13T01:04` покрыл
   **16/16**, включая «Кэширование»; **прежние 4 отчёта сохранены** в истории
   `_reports/index.json`.

### 8.7 Трейсы

`lab04-temporal/traces/*.jsonl` (9 файлов) — авто-ингест (3), Schedule-прогоны (5),
рестарт Worker (2 трейса одного периода). Формат — JSONL из `anlp_core.trace.Tracer`
(`message`/`tool_call`/`tool_result`/`context_estimate`/`usage_reconciled`);
`run_id` в каждой строке. **Секретов нет:**
`rg -n "sk-|OPENROUTER_API_KEY" lab04-temporal/traces/` → пусто. `Workflow ID`/`Run ID`/
`Activity attempts` берутся из `temporal workflow describe`, harness `task_id` —
`ingest:<batch_id>` / `report:<period>`.

---

## 9. Ограничения

- Lab 01–03 не изменяются сверх аддитивного `exclude_dirs` в
  `iter_corpus_files`/`build_corpus_levels`/`ingest_folder`/`run_ingestion`.
- `anlp_l0_reports` создаётся через `bootstrap_es` (идемпотентно); для чистого прогона
  индекс удаляется (`curl -X DELETE`), т.к. `ensure_index` существующий не трогает.
- Файлы `_reports/draft_<period>.md` — черновики анализа (крупный текст вне Temporal
  history); после публикации они совпадают с `topics_<period>.md` и служат артефактом.
- dev-server in-memory: история теряется при остановке — для демонстрации рестарта
  Worker сервер не останавливали; Schedule пересоздаётся после чистого старта.
- Повторные реальные прогоны плодят копии `*-N.md` в корпусе и append-записи каталога —
  перед чистовым состоянием чистить `workspace/data`, `catalog.json`, `runtime/`,
  `traces/` и удалять документы Lab 04 из ES по `document_id`.
