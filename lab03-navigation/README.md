# Lab 03 — Hybrid navigational search (L0/L1/L2)

Пакет `anlp-nav`: навигационный поиск поверх Elasticsearch. Итоговый отчёт лабы
дополняется по прогонам; ниже — статус **Прогона 1 (M0 + M1)**.

## Что готово (Прогон 1: M0 + M1)

- **M0 — каркас**: пакет `anlp-nav` в uv-workspace, `[project.scripts] anlp-nav`,
  `NavSettings` (композиция над `settings_for_lab("lab03-navigation")`),
  переменные `LAB03_*` в `.env.example`.
- **M1 — детерминированные уровни и индексы**:
  - `anlp_nav/schemas.py` — `CorpusDocument` (L0), `DocSummary` (L1), `Fragment` (L2);
  - `anlp_nav/levels.py` — построение L0/L1/L2 из файлов корпуса (секции по
    заголовкам, `fragment_id = sha1(document_id + content_hash + start_line + end_line)`),
    валидация ID/позиций/схем;
  - `anlp_nav/bootstrap_es.py` — mapping L1/L2 с `dense_vector` (dims=1536,
    `index=true`, `similarity=cosine`) и L0-каталог, создание через
    `anlp_core.es.ensure_index` (идемпотентно);
  - `anlp_nav/index.py` — запись L0/L1/L2 идемпотентно по стабильным ID,
    эмбеддинги через `anlp_core.llm.build_embeddings`;
  - `tests/seed_corpus.py` — синтетический корпус (≥40 документов, ≥200
    L2-фрагментов, 5 тем, контрольные факты за пределами первой страницы,
    кросс-документные связи), пишет `manifest.json` и Lab 01-совместимый
    `catalog.json`.

M2–M6 (agentic ingestion, поисковые инструменты, агенты, exhaustive, CLI) —
следующие прогоны.

## Подготовка корпуса и индексов

```bash
uv sync --all-packages
cd lab03-navigation && uv run python tests/seed_corpus.py && cd ..
# индексы создаются, когда поднят Elasticsearch:
uv run python -m anlp_nav.bootstrap_es
```

`bootstrap_es` идемпотентен: существующие индексы не пересоздаются. Для прогона
«с нуля» удалите `anlp_l0`/`anlp_l1`/`anlp_l2` (`curl -X DELETE`).

## Гейт Прогона 1

```bash
uv sync --all-packages
cd lab03-navigation && uv run python tests/seed_corpus.py && cd ..
uv run pytest lab03-navigation -q
uv run mypy --strict common lab01-agent lab02-harness lab03-navigation
uv run pyright
```
