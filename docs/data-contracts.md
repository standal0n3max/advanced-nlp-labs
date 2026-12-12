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
