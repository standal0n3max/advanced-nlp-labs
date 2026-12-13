# Lab 03 — Hybrid navigational search (L0/L1/L2)

Навигационный поиск поверх организатора (Lab 01) и харнесса (Lab 02). Ingestion-агент
организует корпус и строит три уровня в Elasticsearch; главный агент отвечает на
вопросы, **делегирует** сложные задачи deep-субагенту и запускает **полный перебор**
(exhaustive) без top-k. Свой ReAct-цикл не пишется — всё собирается через
`build_organizer_agent` (Lab 01) и `build_harness` (Lab 02).

Реализация — часть монорепозитория `advanced-nlp-labs/` (общая библиотека
`common/anlp_core`, папка лабы `lab03-navigation/`, пакет `anlp-nav`).

![Навигация Lab 03: главный агент + deep/exhaustive + L0/L1/L2](../docs/diagrams/lab03.svg)

*Главный агент отвечает сам, делегирует deep-субагенту или запускает exhaustive-обход;
поиск идёт по уровням L0 (каталог) → L1 (сводки) → L2 (исходные фрагменты).*

---

## 1. Что реализовано

| Компонент | Где | Баллы ТЗ |
|---|---|---|
| Agentic ingestion поверх Lab 1–2, CLI с папкой новых файлов, без дублей | `anlp_nav/ingest.py`, `cli.py` (`ingest --folder`, `--agentic`) | 20 |
| Собственная организация L0/L1/L2 и навигация по ID | `anlp_nav/schemas.py`, `levels.py`, `es_backend.py` | 20 |
| 6 инструментов поиска (L1/L2 × full-text/grep/vector) + навигация | `anlp_nav/search_tools.py`, `es_backend.py` | 20 |
| Главный агент, блокирующее делегирование, deep search | `anlp_nav/agents.py`, `prompt.py` | 20 |
| Exhaustive без top-k, durable-реестр покрытия, partial/resume | `anlp_nav/exhaustive.py`, `registry.py` | 15 |
| README, корпус, воспроизводимость, трейсы | `README.md`, `workspace/`, `traces/` | 5 |

Дополнительно: три навыка с ленивой загрузкой (`navigational_search`,
`exhaustive_scan`, `ingest_corpus`), CLI `ask/chat/coverage/state/history/graph/
pause/resume/cancel/limits`, трейсы реальных прогонов.

---

## 2. Требования

- macOS/Linux, Python **3.11**, [uv](https://docs.astral.sh/uv/).
- Ключ OpenRouter с доступом к чат-модели `deepseek/deepseek-v4.1-flash` и модели
  эмбеддингов (для реальных прогонов).
- **Docker + Elasticsearch** (обязательно: L0/L1/L2 живут в ES).

---

## 3. Установка и подготовка

Все команды — из корня `advanced-nlp-labs/`.

### 3.1 Окружение

```bash
cp .env.example .env          # вписать OPENROUTER_API_KEY
uv sync --all-packages
```

Lab 03-специфичные переменные `.env` (см. `.env.example`): `EMBEDDING_MODEL`,
`LAB03_INDEX_L0/L1/L2`, `LAB03_EMBEDDING_DIM`, `LAB03_PAGE_SIZE`,
`LAB03_SCOPE_MAX_DOCUMENTS/FRAGMENTS/CHARS`. Секреты не коммитятся.

> **Модель эмбеддингов.** По умолчанию используется `baai/bge-m3` (**1024**
> измерения) — эта модель доступна провайдеру `deepinfra`. Если ваш аккаунт
> OpenRouter разрешает только `deepinfra`, `openai/text-embedding-3-small` (1536)
> вернёт `404 No allowed providers`. Размерность `LAB03_EMBEDDING_DIM` **обязана**
> совпадать с моделью: при несовпадении ingestion падает с понятной ошибкой
> (`LAB03_EMBEDDING_DIM` в тексте) ещё до записи в ES.

### 3.2 Elasticsearch

```bash
docker compose up -d
curl -s http://localhost:9200/_cluster/health    # green/yellow
```

### 3.3 Корпус

```bash
cd lab03-navigation
uv run python tests/seed_corpus.py
cd ..
```

Создаёт `workspace/data/` и `workspace/manifest.json` + `workspace/catalog.json`:

- **40 документов**, **328 фрагментов L2**, **5 тематических папок** по 8 документов
  (`agents/`, `networking/`, `search/`, `security/`, `storage/`);
- **8 контрольных фактов** `FACT-CONTROL:` — по одному на документ с номером `04`,
  `07`, `08` в каждой теме (например `storage/07-quorum.md`, `agents/04-delegation.md`),
  включая факты, которые находятся **за пределами первой страницы** выдачи;
- кросс-документные связи в разделе «Связи» (например `storage/08-compression.md` →
  `search/01-inverted-index.md`), что делает корпус связным графом;
- `manifest.json` (замороженный: `document_id`/`path`/`title`/`hash`) и
  Lab 01-совместимый `catalog.json`.

### 3.4 Индексы и ingestion

```bash
uv run python -m anlp_nav.bootstrap_es                     # индексы L0/L1/L2 (+ dense_vector)
uv run anlp-nav ingest --folder workspace/data             # детерминированно + эмбеддинги
# или без сети (быстро, без векторного поиска):
uv run anlp-nav ingest --folder workspace/data --no-embeddings
```

**Agentic ingestion** (LLM сам организует папку новых файлов и строит уровни):

```bash
uv run anlp-nav ingest --folder workspace/incoming --agentic
```

Агент осматривает папку, читает документы, выбирает тему и переносит файлы в
`workspace/data/<тема>/`, регистрирует их в каталоге и пишет выдержки. Затем
детерминированный код строит L0/L1/L2 и записывает их в ES **идемпотентно** (повтор
неизменённых входов не создаёт дублей — стабильные `document_id`/`fragment_id`).

---

## 4. Запуск CLI

```bash
cd lab03-navigation
uv run python -m anlp_nav.cli --task-id demo --thread demo chat
```

Глобальные флаги (`--thread`, `--task-id`, `--label`, `--no-trace`) ставятся **до**
подкоманды.

| Команда | Назначение |
|---|---|
| `ask "текст"` | один запрос главному агенту |
| `chat` | интерактивный диалог (`/exit` для выхода) |
| `ingest --folder <папка> [--agentic] [--no-embeddings]` | ingestion корпуса |
| `bootstrap-es` | создать индексы L0/L1/L2 (идемпотентно) |
| `nav <document_id>` | структура L1 и секции L2 документа |
| `search <l1\|l2> <full-text\|grep\|vector> <query>` | одна из 6 комбинаций поиска |
| `coverage` | покрытие exhaustive-обхода (covered/uncovered) из durable-реестра |
| `status` / `state` / `history` | бюджет, состояние задачи, история |
| `pause` / `resume` / `cancel` | управление задачей |
| `limits --steps 120` | поднять лимит **без** сброса накопленного расхода |
| `graph` | диаграмма графа (mermaid) |

Состояние: `runtime/lab03-navigation/{coverage,budgets,task_state}.sqlite`,
`agent.sqlite` (чекпоинты), артефакты — `runtime/lab03-navigation/artifacts/`.
Всё переживает рестарт процесса.

### Пример диалога

```
you> Что такое кворум репликации по корпусу?
agent> FACT-CONTROL: кворум репликации требует строгого большинства узлов
       — storage/07-quorum.md, строка 13 (document_id f721388e…, fragment_id a9e5d372…).
       Для остального (формулы, числа узлов, поведение при разделении сети)
       недостаточно доказательств — в корпусе этого нет.

you> На какой строке это написано и в каком документе? Дай fragment_id.
agent> Документ storage/07-quorum.md, строка 13, fragment_id a9e5d372… (контекст сохранён).
```

Простые вопросы — напрямую через L1/L2. Сложные («сравни», «разложи на подвопросы»)
главный агент делегирует `delegate_deep`; полный перебор — `delegate_exhaustive`.

---

## 5. Уровни L0/L1/L2 и схемы ES

| Уровень | Индекс | Что хранит | Ключ |
|---|---|---|---|
| **L0** | `anlp_l0` | каталог корпуса: `corpus_id`, `path`, `title`, `document_id`, `content_hash`, `category`, `l1_pointer` | `document_id` |
| **L1** | `anlp_l1` | `document_id`, `title`, `summary`, `structure` (секции с диапазонами строк и указателями на L2), `category`, `content_hash`, `embedding` | `document_id` |
| **L2** | `anlp_l2` | `fragment_id`, `document_id`, `section_id`, `path`, `start_line`, `end_line`, `text`, `position`, `content_hash`, `embedding` | `fragment_id` |

- **Навигация строго по ID: L0 → L1 → L2.** L1 (summary/структура) направляет чтение,
  но **не заменяет** L2-доказательства.
- `fragment_id = sha1(document_id + content_hash + start_line + end_line)` — тот же
  стабильный ключ, что `excerpt_id` в Lab 01; повторный ingestion не создаёт дубль.
- `dense_vector`: `dims=1024`, `similarity=cosine`, `index=true` (HNSW).

---

## 6. Инструменты по агентам

**6 комбинаций поиска** (вход — `level` L1/L2 + опциональный `scope`):

| Инструмент | L1 | L2 |
|---|---|---|
| `full_text_search` | `match` по `summary` | `match` по `text` (BM25) |
| `grep_search` | подстрока в структуре/summary | подстрока в тексте, **точные строки** (не ранжирование) |
| `vector_search` | kNN по эмбеддингу summary | kNN по эмбеддингу фрагмента |

Навигация: `l0_list` (пагинация/`complete=True`), `l1_structure(document_id)`,
`l2_read(fragment_id, radius)` (+ соседи), `l2_list_sections(document_id)`.

| Агент | Инструменты |
|---|---|
| **main** | Lab 01 organizer/catalog + Lab 02 (`read_range`/`read_page`/`web_*`) + 6 поисков + навигация + `delegate_deep`/`delegate_exhaustive` |
| **deep** | 6 поисков + навигация (свой промпт/контекст) |
| **exhaustive** | навигация + `full_text`/`grep` с `complete=True` (без top-k/вектора) + `exhaustive_scan` |

---

## 7. Делегирование (блокирующее)

`delegate_deep` и `delegate_exhaustive` принимают **естественно-языковую задачу**
(плюс метаданные `scope`/`corpus_id`/`parent_task_id`/бюджет), запускают вложенный
агент в **отдельном контексте** (свой `thread_id`, промпт и набор инструментов) и
возвращают структурированный результат:

```json
{"status": "completed", "conclusions": "...", "evidence_refs": [...],
 "open_questions": [], "usage": {...},
 "covered": [...], "uncovered": [], "coverage": {...}}
```

Бюджет субагента списывается в **бюджет родительской задачи** (общий `BudgetLedger`).

> **Nonblocking call — not applicable.** ТЗ рекомендует nonblocking-делегирование, но
> допускает блокирующее. Здесь выбран **блокирующий** вариант: main ждёт субагента,
> границы задаются харнессом (шаги/токены/глубина). DeepAgents/nonblocking не
> используются.

---

## 8. Exhaustive без top-k, coverage и resume

- **Scope** фиксируется из L0 (папка или весь корпус) и конечен.
- Перебираются **все** документы и **все** L2-части; L1 направляет, но не даёт права
  пропустить L2. Full-text/grep читаются в режиме `complete=True` — без top-k и без
  векторной фильтрации.
- **Durable-реестр** покрытия (`registry.py`, SQLite, WAL): документы/фрагменты со
  статусами `pending`/`covered`; переживает рестарт.
- При исчерпании бюджета — **`partial`** с остатком (processed/remaining);
  `resume` продолжает с непокрытых единиц, **не сбрасывая** покрытие;
  **`completed`** — только после проверки всего scope.
- CLI `coverage` показывает covered/uncovered из реестра.

---

## 9. Guardrails, бюджеты, артефакты

Наследуются от Lab 02 без изменений: корень задачи (`workspace/`, `safe_path`),
лимит вывода (`OutputGuard` → артефакты + `read_artifact`), бюджеты
(`reserve`/`reconcile`, `limits` без сброса), компактификация (`before_model`),
cancel/deadline, чекпоинты (`AsyncSqliteSaver`). Расход субагента входит в бюджет
родителя. Навыки подхватываются лениво (Lab 01 + свои).

---

## 10. Тесты и проверка

```bash
uv run pytest lab03-navigation -q                              # 78 passed
uv run mypy --strict common lab01-agent lab02-harness lab03-navigation
uv run pyright
uv run pytest -q                                               # вся регрессия: 220 passed
```

Детерминированные тесты (fake-LLM `ScriptedModel`/`DispatchModel`, фейковый ES)
покрывают: построение L0/L1/L2 и валидацию ID/позиций; 6 комбинаций; дедуп ingestion;
делегирование (текст задачи + отдельный контекст); exhaustive (полный обход, coverage,
partial/resume, отсутствие top-k); границы root/бюджет/вывод; CLI.

---

## 11. Трейсы реальных прогонов

`traces/*.jsonl` (JSONL, событие на строку: `message`/`tool_call`/`tool_result`/
`usage_reconciled`/`context_estimate`/`compaction`). Секретов в трейсах нет.

| Файл | Сценарий |
|---|---|
| `qa1-ask-*.jsonl`, `qa1-followup-*.jsonl` | простой вопрос + follow-up (контекст сохранён между процессами) |
| `six-*.jsonl` | все 6 комбинаций поиска (по одному вызову каждого) |
| `deep-*.jsonl` | делегирование deep: текст задачи, отдельный контекст, ≥2 раунда |
| `exh-*.jsonl` | exhaustive complete: обход папки `storage`, все упоминания кворума |
| `resume-*.jsonl` | exhaustive partial (10/65) → `resume` → completed (65/65) |

В трейсе `exh-*.jsonl` **нет** `vector_search`/top-k — это доказательство полного
перебора. В `deep-*.jsonl` виден вызов `delegate_deep` с естественно-языковым
заданием и последующие раунды навигации субагента.

---

## 12. Ограничения

- **Блокирующее делегирование** (nonblocking — not applicable, см. §7).
- Корпус синтетический и намеренно «шаблонный»: у части документов совпадают
  `content_hash` фрагментов, поэтому метрики дедупликации/релевантности на нём
  условны.
- `grep` подтверждает подстроку в коде поверх ES-отбора; для очень длинных
  фрагментов сниппет обрезан, поэтому подтверждение идёт по обрезанному тексту.
- Векторный поиск требует модели эмбеддингов, доступной вашему провайдеру
  OpenRouter (см. §3.1).
- Выход лабы (L0/L1/L2, `manifest.json`, ingestion CLI) переиспользуется в Lab 04.
