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
| 2 | Task 1: `IngestWorkflow` + `ingest_activity` + Worker/Client (M2) | план |
| 3 | Task 2: `TopicReportWorkflow` + Schedule + отчёты (M3) | план |
| 4 | Реальные прогоны, трейсы, README, данные (M4) | план |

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

## 5. Контракты данных (M0)

`anlp_temporal/contracts.py` — pydantic-модели входа/выхода Workflow, **sandbox-safe**
(импортируют только `pydantic`; никаких `langchain`/`elasticsearch`/`anlp_*`), потому
что их читают и `workflows.py` в sandbox Temporal, и `activities.py`:

- `IngestRequest` = `{folder, batch_id}`; `IngestSummary` = `{documents, fragments, batch_id, status}`;
- `ReportRef` = `{report_id, path, period, documents_covered, documents_total, status}`
  (текст отчёта — в файле, не в Temporal history).

Durable-ключи: `ingest:<batch_id>` (Task 1), `report:<period>` (Task 2) — помощники
`ingest_batch_key` / `report_period_key`.

---

## 6. Тесты и проверка

```bash
uv sync --all-packages
uv run pytest lab04-temporal -q     # 25 passed
uv run mypy --strict common lab01-agent lab02-harness lab03-navigation lab04-temporal
uv run pyright
```

Детерминированные тесты (без Temporal, LLM и сети) покрывают: фильтрацию файлов
(расширения/временные имена), окно стабильности и его перезапуск при изменении,
`batch_id` (детерминизм и зависимость от набора), дедуп по durable-ключу,
rescan-on-restart (с ключом и без), CLI-парсер и вывод `detect-once`.

> **Пакет тестов назван `lab04_tests`, а не `tests`.** План предлагал
> `tests/__init__.py`, чтобы избежать граблей Lab 03 (`Duplicate module named
> "conftest"`), но при общем `mypy_path` имя `tests` конфликтует с уже существующим
> пакетом `tests` в Lab 03 (`Duplicate module named "tests"`). Уникальное имя пакета
> убирает коллизию и позволяет mypy/pyright реально проверять тесты Lab 04.

---

## 7. Ограничения (прогон 1)

- Workflows, Activities, Worker, Client, Schedule, отчёты, `prompt.py`,
  `bootstrap_es.py` — **не** реализованы (M2/M3). CLI сейчас умеет только
  `detect-once`/`detect-watch`.
- Temporal Service/Worker не поднимаются; сеть, OpenRouter и ES не используются.
- Lab 01–03 не изменяются; аддитивный `exclude_dirs` для `run_ingestion` — это M3.
- Детектор не ставит durable-ключи — это осознанно (ключ ставит Activity в M2).
