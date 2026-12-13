# Контракты данных

Общие контракты, связывающие Lab 01 → Lab 03.

## Каталог документов (`workspace/catalog.json`)

Реализация — `anlp_core.schemas.CatalogDocument`.

| Поле | Тип | Смысл |
|---|---|---|
| `document_id` | str (UUID) | Стабильная идентичность; не выводится из пути, переживает `move` |
| `original_path` | str | Исходный путь (workspace-relative) |
| `current_path` | str | Текущий путь (workspace-relative) |
| `title` | str | Заголовок |
| `category` | str | Тема/папка |
| `content_hash` | str (sha256) | Хэш содержимого (не имени/пути); переживает `move` |
| `indexing_status` | enum | `indexed` \| `pending` \| `error` \| `empty` |

## Выдержка Elasticsearch (индекс `anlp_excerpts`)

Реализация — `anlp_core.schemas.Excerpt`. Mapping — `lab01-agent/anlp_agent/bootstrap_es.py`.

| Поле | Тип | Смысл |
|---|---|---|
| `excerpt_id` | keyword | Стабильный ключ = `sha1(document_id + content_hash + start_line + end_line)` |
| `document_id` | keyword | Ссылка на `CatalogDocument.document_id` |
| `current_path` | keyword | Путь на момент индексации; обновляется после `move` |
| `title`, `category` | text/keyword | Метаданные |
| `text` | text | Точный фрагмент исходного текста |
| `start_line`, `end_line` | integer | Диапазон строк (1-based) |
| `content_hash` | keyword | Хэш версии документа |
| `indexed_at` | date | Время записи |

Инварианты:

- `excerpt.document_id → catalog.document_id` — переход от совпадения к файлу и его папке.
- Повторная индексация неизменённого файла не создаёт дубль (тот же `excerpt_id`).
- После `move` обновляется `current_path` в каталоге и в Elasticsearch.
- `document_id` — UUID, не выводится из пути и переживает перемещения.

## Уровни L0/L1/L2 (Lab 03)

Реализация — `anlp_nav.schemas` (`CorpusDocument`, `DocSummary`, `Fragment`),
построение — `anlp_nav.levels`, mapping — `anlp_nav.bootstrap_es`.

### L0 — `anlp_l0` (`CorpusDocument`)

| Поле | Тип | Смысл |
|---|---|---|
| `corpus_id` | keyword | Идентификатор корпуса (`lab03-navigation`) |
| `document_id` | keyword | Стабильный ID (совместим с Lab 01) |
| `path` | keyword | Путь относительно `workspace/data` |
| `title` | text | Заголовок документа |
| `content_hash` | keyword | sha256 содержимого |
| `category` | keyword | Тема/папка |
| `l1_pointer` | keyword | Указатель на запись L1 (= `document_id`) |

### L1 — `anlp_l1` (`DocSummary`)

| Поле | Тип | Смысл |
|---|---|---|
| `document_id` | keyword | Ключ (совпадает с L0) |
| `title`, `summary` | text | Заголовок и сводка (summary — **не** цитата L2) |
| `structure` | nested | Секции: `section_id`, `title`, `start_line`, `end_line` |
| `category`, `content_hash` | keyword | Метаданные версии |
| `embedding` | dense_vector (1024, cosine) | Эмбеддинг сводки |

### L2 — `anlp_l2` (`Fragment`)

| Поле | Тип | Смысл |
|---|---|---|
| `fragment_id` | keyword | `sha1(document_id + content_hash + start_line + end_line)` |
| `document_id`, `section_id` | keyword | Ссылки на L1/L0 и секцию |
| `path` | keyword | Путь исходного файла |
| `start_line`, `end_line` | integer | Диапазон строк (1-based) |
| `text` | text | Точный фрагмент текста |
| `position` | integer | Порядок фрагмента в документе |
| `content_hash` | keyword | Хэш версии |
| `embedding` | dense_vector (1024, cosine) | Эмбеддинг фрагмента |

Инварианты:

- `fragment.document_id → l1.document_id → l0.document_id` — сквозная связь по ID.
- `fragment` мапится на исходный файл и диапазон строк; summary L1 не выдаётся за цитату.
- Повторный ingestion неизменённого документа не создаёт дубль (те же `document_id`/`fragment_id`).
- Размерность `embedding` совпадает с `LAB03_EMBEDDING_DIM` (иначе ingestion падает заранее).
- `manifest.json` (`document_id`/`path`/`title`/`hash`) — замороженный снимок корпуса для Lab 04.

## Temporal-контракты и отчёты (Lab 04)

Реализация — `lab04-temporal/anlp_temporal/contracts.py` (sandbox-safe pydantic,
импортирует только `pydantic`), реестр — `anlp_temporal/reports.py`.

### Вход/выход Workflow (`contracts.py`)

| Модель | Поля | Роль |
|---|---|---|
| `IngestRequest` | `folder`, `batch_id`, `policy` | вход `IngestWorkflow` |
| `ActivityPolicy` | `maximum_attempts`, `heartbeat_seconds`, `start_to_close_seconds` | retry/timeout Activity |
| `IngestSummary` | `documents`, `fragments`, `batch_id`, `status` | выход `IngestWorkflow` |
| `ReportScope` | `document_ids` (tuple), `corpus_hash` | замороженный scope анализа |
| `AnalyzeRequest` | `period`, `scope`, `policy` | вход `analyze_activity` |
| `ReportDraft` | `report_id`, `period`, `title`, `draft_path`, `corpus_hash`, `documents_covered`, `documents_total`, `status` | выход анализа (текст — в файле) |
| `ReportRef` | `report_id`, `path`, `period`, `documents_covered`, `documents_total`, `status` | выход `TopicReportWorkflow` |

Через Temporal history идут только эти лёгкие модели: крупный markdown-отчёт живёт в
файле `_reports/topics_<period>.md`, а черновик анализа — в `_reports/draft_<period>.md`.

### Отчёт на L0 — индекс `anlp_l0_reports`

| Поле | Тип | Смысл |
|---|---|---|
| `report_id` | keyword | `sha1(period)[:32]` — `_id` записи (идемпотентный upsert) |
| `period` | keyword | Период отчёта (`YYYY-MM-DDTHH:MM`) |
| `path` | keyword | `_reports/topics_<period>.md` |
| `title` | text | Заголовок отчёта |
| `created_at` | date | Время публикации (UTC) |
| `documents_covered`, `documents_total` | integer | Покрытие scope |
| `status` | keyword | `completed` \| `partial` |
| `corpus_hash` | keyword | `sha1` отсортированного списка `document_id` замороженного scope |

Отдельный индекс (**не** `anlp_l0`) — чтобы отчёты не становились входными данными
анализа (ТЗ Lab 04:509). «Entry in corpus structure» (ТЗ:536) — запись в
`anlp_l0_reports` + `_reports/index.json`.

### `_reports/index.json`

```json
{"latest": "<report_id>", "reports": [
  {"report_id": "...", "period": "...", "path": "_reports/topics_<period>.md",
   "title": "...", "created_at": "...", "documents_covered": 16,
   "documents_total": 16, "status": "completed"}]}
```

Идемпотентность: запись обновляется по `report_id` (повтор не плодит дубль), `latest`
указывает на последний отчёт. Отчёт открывается «с L0» через CLI `reports`/`reports-open`.

### Durable-ключи (`anlp_harness.state.StateStore`)

`ingest:<batch_id>` (Task 1) и `report:<period>` (Task 2), общий `task_id =
"lab04-temporal"`. Ключ ставится **внутри Activity после успешной записи** (L0/L1/L2 +
статус для ингеста; после публикации для отчёта), поэтому падение run не теряет
файл/отчёт, а повтор не создаёт дубль. `indexing_status` корпуса (`indexed`/`error`)
подтверждается в `catalog.json` (ТЗ:493).
