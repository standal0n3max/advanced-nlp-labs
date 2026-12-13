# Lab 01 — Agent: LangGraph, ReAct, tools, MCP и skills

Разговорный CLI-помощник по организации локальных документов. Читает
`workspace/input/`, предлагает структуру и переносит файлы в `workspace/data/`,
ведёт сервисный каталог и по запросу пишет выдержки с метаданными в
**Elasticsearch через MCP**. Выход лабы (каталог + индекс выдержек) — фундамент
для Lab 03 (Hybrid navigational search).

Реализация — часть монорепозитория `advanced-nlp-labs/` (общая библиотека
`common/anlp_core`, папка лабы `lab01-agent/`).

![Граф агента Lab 01: ReAct, 8 инструментов, MCP, навыки](../docs/diagrams/lab01.svg)

*ReAct-цикл (`build_organizer_agent`) с восемью файловыми инструментами, MCP-инструментами
Elasticsearch и ленивыми навыками; история — в `SqliteSaver`.*

---

## 1. Что реализовано

| Компонент | Где | Баллы ТЗ |
|---|---|---|
| Prebuilt ReAct (`create_agent`), системный промпт, история CLI, понимание графа | `anlp_agent/agent.py`, `prompt.py`, `cli.py` | 20 |
| Восемь типизированных инструментов, организация и перемещения | `anlp_agent/tools.py` | 25 |
| Elasticsearch через MCP: запись + поиск, метаданные, дедупликация | `anlp_core/mcp.py`, `bootstrap_es.py` | 25 |
| Два навыка с ленивой загрузкой | `anlp_core/skills.py`, `skills/*/SKILL.md` | 15 |
| Каталог для навигации, проверки, воспроизводимость | `anlp_agent/catalog.py`, `workspace/catalog.json` | 15 |

Дополнительно: детерминированные инструменты каталога и подготовки выдержек
(`catalog_*`, `file_hash`, `excerpt_key`, `read_lines`) — чтобы `document_id`
не выводился из пути, а `excerpt_id` был стабильным и дедуплицируемым.

---

## 2. Требования

- macOS/Linux, Python **3.11**, [uv](https://docs.astral.sh/uv/).
- Docker (для Elasticsearch 8.x).
- Go 1.21+ — только для установки MCP-сервера (бинарь `mcp-elasticsearch`).
- Ключ OpenRouter с доступом к `deepseek/deepseek-v4.1-flash`.

---

## 3. Установка и подготовка

Все команды выполняются из корня `advanced-nlp-labs/`.

### 3.1 Окружение

```bash
cp .env.example .env          # вписать OPENROUTER_API_KEY
uv sync --all-packages
```

Файл `.env` (см. `.env.example`) задаёт: `OPENROUTER_API_KEY`, `LLM_MODEL`,
`LLM_BASE_URL`, `ES_URL`, `ES_INDEX_EXCERPTS`, `MCP_ES_COMMAND`,
`MCP_ES_ADDRESSES`, `MCP_ES_VERSION`, лимиты инструментов. Секреты не коммитятся.

### 3.2 Elasticsearch

```bash
docker compose up -d
curl -s http://localhost:9200/_cluster/health   # ожидаем status green/yellow
uv run python -m anlp_agent.bootstrap_es        # создаёт индекс anlp_excerpts с mapping
```

`bootstrap_es` идемпотентен: повторный запуск не меняет существующий индекс.
Mapping индекса `anlp_excerpts`: `excerpt_id` (keyword), `document_id` (keyword),
`current_path` (keyword), `title` (text), `category` (keyword), `text` (text),
`start_line` (int), `end_line` (int), `content_hash` (keyword), `indexed_at` (date).

### 3.3 MCP-сервер Elasticsearch

Используется готовый сервер [AeaZer/mcp-elasticsearch](https://github.com/AeaZer/mcp-elasticsearch)
(Go, stdio, ES 7–9). Официальный `elastic/mcp-server-elasticsearch` **не подходит**:
все его инструменты `readOnlyHint: true`, записи нет.

```bash
go install github.com/AeaZer/mcp-elasticsearch@latest   # v1.0.0 -> ~/go/bin/mcp-elasticsearch
```

Убедитесь, что `~/go/bin` в `PATH`. Сервер даёт 12 инструментов, из них
используются `es_document_index` (upsert по `id`), `es_search`, `es_document_update`,
`es_bulk`. Версия сервера зафиксирована (v1.0.0), конфигурация — через env
(`ES_ADDRESSES`, `ES_VERSION`, `MCP_PROTOCOL=stdio`).

### 3.4 Тестовые данные

`workspace/input/` содержит 13 файлов (≥3 темы: поиск/индексы, проекты,
курсы), включая пустой `empty_note.md`, неоднозначный `ambiguous_mixed.md` и два
одноимённых `readme.md` в разных подпапках. Два файла для добавления в ходе сессии
лежат в `workspace/incoming/` (`vector_search.md`, `ops_runbook.md`).

Восстановить исходный набор (если прогон его изменил):

```bash
cd lab01-agent
uv run python tests/seed_workspace.py
```

`workspace/data/` и `workspace/catalog.json` в репозитории — **результат
записанного демо-прогона** (см. трейсы). Исходный `workspace/input/` — стартовое
состояние; чтобы воспроизвести организацию с нуля, восстановите input скриптом
выше, очистите `data/` и `catalog.json` и выполните сценарий (раздел 11).

---

## 4. Запуск CLI

```bash
cd lab01-agent
uv run python -m anlp_agent.cli --thread demo chat
```

Команды:

| Команда | Назначение |
|---|---|
| `ask "текст"` | один запрос |
| `chat` | интерактивный диалог (`/exit` для выхода) |
| `state` | текущее состояние графа |
| `history` | история чекпоинтов |
| `graph` | диаграмма графа (mermaid) |

Полезные флаги: `--thread ID` (история по ID), `--label NAME` (имя трейса),
`--no-mcp` (без MCP, отладка), `--no-trace` (без JSONL-трейса).

История хранится в `runtime/agent.sqlite` (`AsyncSqliteSaver`), поэтому контекст
сохраняется между запусками процесса. Трейсы — в `traces/*.jsonl`.

---

## 5. Пример диалога

```
you> Посмотри папку input. Организуй документы по темам в data.
agent> [load_skill(organize_files)] [ls(input)] [read(...)] [move(...)] [catalog_upsert(...)]
       Перемещено 12 файлов в data/{search,indexes,courses,projects,meetings,misc}.
       Пустой empty_note.md оставлен со статусом empty.

you> Положи в Elastic выдержки из трёх документов про поиск.
agent> [load_skill(index_excerpts)] [catalog_list] [read_lines] [excerpt_key]
       [es_document_index(id=excerpt_id)] [es_search] [catalog_set_status(indexed)]
       Записаны 3 выдержки, поиск подтверждает запись.

you> Что у нас есть про ранжирование BM25? Открой источник.
agent> [es_search("BM25")] -> data/search/search_ranking.md (строки 3–5)
       [read(data/search/search_ranking.md)] ...

you> Я добавил два новых файла. Обработай только новые.
agent> [ls(input)] -> vector_search.md, ops_runbook.md
       Перемещены в data/search и data/ops, зарегистрированы в каталоге.
```

Полные трейсы каждого сценария — в `traces/` (см. раздел 9).

---

## 6. Граф агента (prebuilt ReAct)

`create_agent` из LangChain (построен на LangGraph) — свой цикл не пишется.
Фактический граф (`uv run python -m anlp_agent.cli graph`):

```mermaid
graph TD;
    __start__([__start__]):::first
    model(model)
    tools(tools)
    ToolCallLimitMiddleware\2eafter_model(ToolCallLimitMiddleware.after_model)
    ModelCallLimitMiddleware\2ebefore_model(ModelCallLimitMiddleware.before_model)
    ModelCallLimitMiddleware\2eafter_model(ModelCallLimitMiddleware.after_model)
    __end__([__end__]):::last
    ModelCallLimitMiddleware\2eafter_model --> ToolCallLimitMiddleware\2eafter_model;
    ModelCallLimitMiddleware\2ebefore_model -.-> __end__;
    ModelCallLimitMiddleware\2ebefore_model -.-> model;
    ToolCallLimitMiddleware\2eafter_model -.-> ModelCallLimitMiddleware\2ebefore_model;
    ToolCallLimitMiddleware\2eafter_model -.-> __end__;
    ToolCallLimitMiddleware\2eafter_model -.-> tools;
    __start__ --> ModelCallLimitMiddleware\2ebefore_model;
    model --> ModelCallLimitMiddleware\2eafter_model;
    tools -.-> ModelCallLimitMiddleware\2ebefore_model;
```

### Как это работает (по трейсу)

1. **Узел модели** (`model`): модель получает историю сообщений и список
   инструментов. Если нужен инструмент — возвращает `AIMessage` с `tool_calls`.
2. **Условная маршрутизация**: если у сообщения есть `tool_calls`, граф идёт в
   узел `tools`; иначе — к `__end__`.
3. **Узел инструментов** (`tools`): выполняет вызовы, создаёт `ToolMessage` с
   корректным `tool_call_id` и добавляет их к сообщениям.
4. **Возврат к модели**: `tools → model`. Модель видит результат и либо вызывает
   следующий инструмент, либо выдаёт финальный ответ.
5. **Накопление сообщений**: reducer `add_messages` дополняет историю, поэтому
   пары tool call/result сохраняются и не дублируются.
6. **Завершение**: когда модель отвечает без `tool_calls`, граф идёт к `__end__`.
   Лимиты (`ModelCallLimitMiddleware`, `ToolCallLimitMiddleware`) останавливают
   зацикленный случай.

В трейсе `traces/02-index-*.jsonl` видны события `graph` (узлы `model`/`tools`),
`tool_call`/`tool_result` и `message` — реальная последовательность
model → tools → model → … → end.

---

## 7. Восемь инструментов (`anlp_agent/tools.py`)

| Инструмент | Аргументы | Поведение |
|---|---|---|
| `read` (cat/read) | `path` | текст файла, путь, флаг обрезки |
| `head` | `path, n` | первые n строк (n > 0) |
| `tail` | `path, n` | последние n строк в исходном порядке; пустой файл → пусто |
| `grep` | `pattern, path, recursive, max_matches` | литеральная подстрока; путь, 1-based строка, текст; лимит и остаток |
| `ls` | `path` | один уровень: имя, тип, размер; стабильный порядок |
| `write` | `path, content, mode` | UTF-8 overwrite/append, создаёт родительские папки |
| `move` | `source, destination` | перенос; не перезаписывает молча; возвращает старый/новый путь или конфликт |
| `web_fetch` | `url` | таймаут и лимит размера; original/final URL, статус, текст, обрезка |

Все пути ограничены `workspace/` через `anlp_core.paths.safe_path` (нормализация,
`resolve()`, containment, запрет `../` и symlink-побега). Каждый инструмент
возвращает согласованный JSON success/error, ошибки (невалидный `n`, отсутствующий
файл, конфликт имён, HTTP-ошибка, таймаут) становятся наблюдениями агента.

---

## 8. Elasticsearch через MCP

- **Запись**: `es_document_index(index="anlp_excerpts", id=excerpt_id, body={...})`.
  Upsert по стабильному `id`, поэтому повторная индексация неизменённого файла
  не создаёт дубль.
- **Поиск**: `es_search` — модель видит результаты, потому что интерцептор
  `_expose_structured_content` добавляет `structuredContent` (хиты) в текстовый
  контент ответа (по умолчанию сервер отдаёт только «Search executed successfully»).
- **Обновление пути после move**: `es_search` по `document_id` →
  `es_document_update`/`es_bulk` меняет `current_path`.
- **Отказ MCP/Elasticsearch**: если MCP-сервер не поднимается, `build_organizer_agent`
  логирует предупреждение и пишет событие `mcp_unavailable` в трейс, но агент
  всё равно собирается — организация файлов продолжается. Системный промпт
  запрещает помечать индексацию успешной в этом случае (статус `pending`/`error`,
  pending synchronization в каталоге). Демонстрация — `traces/07-mcp-down-*.jsonl`.

Особенность сервера: переменная окружения — `ES_ADDRESSES` (не `ES_URL`).

---

## 9. Контракты данных (для Lab 3)

### Каталог `workspace/catalog.json`

```json
{
  "<document_id>": {
    "document_id": "uuid4-hex",
    "original_path": "input/notes/search.md",
    "current_path": "data/search/notes.md",
    "title": "Search notes",
    "category": "search",
    "content_hash": "sha256 содержимого",
    "indexing_status": "indexed | pending | error | empty"
  }
}
```

- `document_id` — UUID, не выводится из пути, переживает `move`.
- `content_hash` — SHA-256 содержимого (не имени/пути); при перемещении сохраняется.

### Выдержка в индексе `anlp_excerpts`

`excerpt_id`, `document_id`, `current_path`, `title`, `category`, `text`,
`start_line`, `end_line`, `content_hash`, `indexed_at`.

- `excerpt_id = sha1(document_id + content_hash + start_line + end_line)` —
  стабильный ключ диапазона строк внутри версии документа (дедупликация).
- Связь: `excerpt.document_id → catalog.document_id`; `current_path` задаёт
  расположение; диапазоны строк 1-based включительно.
- Пустые файлы остаются в каталоге со статусом `empty` и не индексируются.

Экспорт текущих записей индекса: `workspace/excerpts_export.json`
(воспроизводимая команда — `curl -s "http://localhost:9200/anlp_excerpts/_search?size=100"`).

---

## 10. Навыки (skills)

Две папки в `skills/` с `SKILL.md` (name, description, процедура):

- `organize_files` — осмотр, выбор структуры, неоднозначность, перемещение,
  обновление каталога.
- `index_excerpts` — выбор выдержек, метаданные, запись в ES, проверка поиском,
  синхронизация путей после move.

В системном промпте — только метаданные (name + description). Полный текст
загружается инструментом `load_skill(name)` по требованию, поэтому оба навыка
целиком на каждый запрос не грузятся.

---

## 11. Тесты и проверки

```bash
cd lab01-agent
uv run pytest tests/ -q          # 28 тестов (инструменты, каталог, граф)
cd ..
uv run mypy common lab01-agent   # Success: no issues found
uv run pyright                   # 0 errors (strict)
```

Покрыто: контракты всех 8 инструментов, `web_fetch` success/HTTP error/таймаут
(локальный HTTP-сервер со «медленным» эндпоинтом), безопасность путей (`../`,
symlink, абсолютный путь), невалидный `n`, конфликты; каталог (UUID/hash переживают
move, пустой файл, битый JSON); дедупликация `excerpt_id`; ленивая загрузка навыков;
граф на детерминированной fake-LLM (model → tools → model, сохранение истории,
**остановка зацикливания лимитом** `ModelCallLimitMiddleware`); **недоступный MCP**
не роняет сборку агента (событие `mcp_unavailable` в трейсе).

Сквозные сценарии (требуют ES + MCP + OpenRouter):

```bash
printf '%s\n' 'Посмотри папку input и организуй документы по темам в data' \
  | uv run python tests/scenario_run.py demo
```

---

## 12. Трейсы сценариев

| Файл | Сценарий |
|---|---|
| `traces/01-organize-*.jsonl` | первичная организация 12 файлов в 5 тем |
| `traces/02-index-*.jsonl` | запись выдержек 3 документов через MCP + поиск |
| `traces/03-repeat-move-search-*.jsonl` | повторная индексация (дедуп), move + синхронизация пути, поиск |
| `traces/04-newfiles-browse-*.jsonl` | два новых файла в сессии, повторный `ls`, просмотр папки |
| `traces/05-errors-*.jsonl` | `../`, `/etc/passwd`, отсутствующий файл, конфликт имён |
| `traces/06-cli-*.jsonl` | CLI `ask` с сохранением истории |
| `traces/07-mcp-down-*.jsonl` | недоступный MCP: организация продолжается, индексация не помечена успешной |

Формат записи: `{ts, run_id, kind, ...}`; `kind` ∈ `message | tool_call |
tool_result | graph | mcp_unavailable`. Секреты в трейсы не попадают (в `.env`
ключ, в трейс — нет).

---

## 13. Структура

```
advanced-nlp-labs/
├── common/anlp_core/        # config, llm(+embeddings), paths, schemas, trace,
│                            # es, mcp, skills, agent (общий каркас, lab-агностичен)
└── lab01-agent/
    ├── anlp_agent/
    │   ├── agent.py         # build_organizer_agent (поверх anlp_core.agent)
    │   ├── tools.py         # 8 инструментов
    │   ├── catalog.py       # UUID, hash, catalog.json + инструменты каталога
    │   ├── bootstrap_es.py  # mapping индекса anlp_excerpts (обёртка над anlp_core.es)
    │   ├── prompt.py        # системная инструкция
    │   └── cli.py           # async CLI (ask/chat/state/history/graph)
    ├── skills/{organize_files,index_excerpts}/SKILL.md
    ├── workspace/{input,incoming,data}/, catalog.json, excerpts_export.json
    ├── tests/               # test_tools, test_catalog, test_graph, scenario_run, seed_workspace
    └── traces/*.jsonl
```

Общая инфраструктура (`common/anlp_core/`): `config` (lab-агностичные пути через
`lab_root`), `llm` (`build_chat_model` + `build_embeddings`), `paths`, `schemas`,
`trace`, `es` (клиент + создание индекса), `mcp` (MCP-подключения), `skills`
(ленивая загрузка по списку каталогов), `agent` (`build_agent` + `TraceMiddleware`).
Lab 02-04 переиспользуют эти модули и `build_organizer_agent`.

---

## 14. Ограничения

- Один локальный single-node Elasticsearch; аутентификация отключена
  (`xpack.security.enabled=false`) — только для учебной среды.
- CLI асинхронный (MCP-инструменты асинхронные); фоновые наблюдатели за файлами
  не реализованы — новые файлы обнаруживаются повторным `ls` по запросу.
- Переиндексация изменённого файла создаёт новые выдержки для новых диапазонов;
  удаление старых версий не реализовано (ТЗ этого не требует).
- `deepseek/deepseek-v4.1-flash` через OpenRouter: при перегрузке провайдера
  возможны повторы — учтены `max_retries` и лимиты исполнения.
- PDF/OCR/изображения и большие документы вне области лабы.

---

## 15. Before submission

- [x] Запуск по README с нуля (uv sync → docker compose → bootstrap_es → MCP → CLI).
- [x] Prebuilt ReAct (`create_agent`), системный промпт, история CLI, диаграмма
      графа и объяснение (раздел 6).
- [x] Восемь типизированных инструментов, реальные перемещения input → data и
      data → data.
- [x] Новые файлы в ходе сессии обрабатываются повторным `ls`.
- [x] Запись и поиск через MCP (не прямой вызов ES), ≥3 документа проиндексированы.
- [x] Два навыка с ленивой загрузкой.
- [x] Каталог и выдержки ссылаются на существующие файлы; дедуп подтверждён;
      `document_id`/hash переживают move; путь синхронизируется в ES и каталоге.
- [x] Тестовые данные, трейсы каждого сценария, экспорт индекса.
- [x] `mypy --strict` и `pyright --strict` без ошибок.
- [x] Таймаут `web_fetch` покрыт тестом (`/slow` эндпоинт), зацикливание
      останавливается лимитом вызовов модели, недоступный MCP не роняет агент
      (тесты + трейс `07-mcp-down-*.jsonl`).
