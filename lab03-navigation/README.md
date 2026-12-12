# Lab 03 — Hybrid navigational search (L0/L1/L2)

Пакет `anlp-nav`: навигационный поиск поверх Elasticsearch. Итоговый отчёт лабы
дополняется по прогонам; ниже — статус **Прогона 1 (M0 + M1)**.

## Что готово

- **Прогон 1 (M0 + M1)** — каркас, детерминированные L0/L1/L2, mapping и индексация.
- **Прогон 2 (M2 + M3)** — ingestion и поисковые инструменты.

### M2 — ingestion (`anlp_nav/ingest.py`)

- `ingest_folder(folder)` — детерминированное ядро: строит L0/L1/L2 по корпусу,
  валидирует и пишет в ES идемпотентно (без LLM/сети, если `with_embeddings=False`).
- `build_ingestion_agent` / `run_ingestion` — agentic-надстройка поверх Lab 01
  (`build_organizer_agent`) и Lab 02 (`build_harness`); агент организует папку
  (`workspace/incoming`), после чего код валидирует ID/позиции и индексирует.
- Повторный ingestion неизменённых входов не создаёт дублей (стабильные ID).

### M3 — поисковые инструменты (`anlp_nav/search_tools.py`, `anlp_nav/es_backend.py`)

6 комбинаций **full-text / grep / vector** × **L1 / L2** + навигация:

| Инструмент | Уровень | Семантика |
|------------|---------|-----------|
| `full_text_search` | L1/L2 | ранжированный `match`/`multi_match` (BM25) |
| `grep_search` | L1/L2 | литеральная подстрока, подтверждение в коде (не ранжированная) |
| `vector_search` | L1/L2 | `knn` по `dense_vector` (cosine) |
| `l0_list` | L0 | пагинируемый листинг корпуса |
| `l1_structure` | L1 | summary + секции со ссылками на строки |
| `l2_read` | L2 | фрагмент по ID + соседи |
| `l2_list_sections` | L1→L2 | секции и их L2-фрагменты |

- `scope` (папка/файл) ограничивает поиск; `page`/`cursor` пагинируют ответ
  (page size ограничивает один ответ, не общий результат).
- `complete=True` — полная выдача без top-k (для exhaustive); векторный поиск в этом
  режиме запрещён.
- `build_exhaustive_tools` — набор exhaustive: без `vector_search`, с untruncated
  full-text/grep.
- Бэкенды за общим контрактом `SearchBackend` (Protocol): `ElasticBackend` (реальный
  ES) и `MemoryBackend` (тесты, fake-ES-мок).

M4–M6 (агенты, делегирование, exhaustive-реестр, CLI chat, README-финал) — следующие
прогоны.

## Подготовка корпуса и индексов

```bash
uv sync --all-packages
cd lab03-navigation && uv run python tests/seed_corpus.py && cd ..
docker compose up -d                       # Elasticsearch для ingestion/поиска
uv run python -m anlp_nav.bootstrap_es     # индексы L0/L1/L2 (+ dense_vector)
uv run anlp-nav ingest --folder workspace/data   # построить уровни и записать в ES
uv run anlp-nav nav <document_id>                # структура L1 → секции L2
uv run anlp-nav search l2 grep "FACT-CONTROL"    # одна из 6 комбинаций
```

`bootstrap_es` идемпотентен: существующие индексы не пересоздаются. Для прогона
«с нуля» удалите `anlp_l0`/`anlp_l1`/`anlp_l2` (`curl -X DELETE`).

## Гейт Прогона 2 (M2 + M3)

```bash
docker compose up -d && curl -s http://localhost:9200/_cluster/health   # green/yellow
uv run python -m anlp_nav.bootstrap_es
uv run pytest lab03-navigation -q
uv run mypy --strict common lab01-agent lab02-harness lab03-navigation
uv run pyright
```
