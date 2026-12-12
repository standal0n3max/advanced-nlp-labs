"""Генератор синтетического корпуса Lab 03 (детерминированный).

ТЗ Lab 03 («Данные»): ≥40 документов, ≥200 L2-фрагментов, несколько тематических
папок, точные термины + семантические парафразы + кросс-документные связи,
контрольные факты (в том числе **за пределами первой страницы** выдачи) и конечный
scope для полного перебора (M5).

Генератор пишет:

- сами файлы корпуса в `workspace/data/<тема>/<NN>-<slug>.md`;
- `workspace/manifest.json` — замороженный листинг (`document_id`, `path`, `title`,
  `hash`) для воспроизводимости и входа Lab 04;
- `workspace/catalog.json` — Lab 01-совместимый каталог (`CatalogDocument`).

`document_id` выводится детерминированно из относительного пути
(`anlp_nav.levels.default_document_id`), поэтому повторный запуск даёт тот же
корпус, те же ID и те же `fragment_id` — повторный ingestion не создаёт дублей.

Запуск (из корня `advanced-nlp-labs/`):

    cd lab03-navigation && uv run python tests/seed_corpus.py
"""

from __future__ import annotations

import json
from pathlib import Path

from anlp_nav.config import CORPUS_ID, NAV_LAB
from anlp_nav.levels import (
    build_corpus_levels,
    validate_levels,
)
from anlp_core.config import settings_for_lab

# --- Описание корпуса: 5 тем × 8 документов = 40 документов ---

THEMES: tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...] = (
    (
        "storage",
        "Хранилища",
        (
            ("Репликация", "replication"),
            ("Шардирование", "sharding"),
            ("Консистентность", "consistency"),
            ("Снапшоты", "snapshots"),
            ("Компакция", "compaction"),
            ("Кэширование", "caching"),
            ("Кворум", "quorum"),
            ("Сжатие", "compression"),
        ),
    ),
    (
        "search",
        "Поиск",
        (
            ("Инвертированный индекс", "inverted-index"),
            ("BM25", "bm25"),
            ("Векторный поиск", "vector-search"),
            ("Гибрид", "hybrid"),
            ("Реранжирование", "reranking"),
            ("Анализаторы", "analyzers"),
            ("Фасеты", "facets"),
            ("Пагинация", "pagination"),
        ),
    ),
    (
        "agents",
        "Агенты",
        (
            ("Планирование", "planning"),
            ("Память", "memory"),
            ("Инструменты", "tools"),
            ("Делегирование", "delegation"),
            ("Guardrails", "guardrails"),
            ("Трейсинг", "tracing"),
            ("Компактификация", "compaction"),
            ("Бюджеты", "budgets"),
        ),
    ),
    (
        "networking",
        "Сети",
        (
            ("Таймауты", "timeouts"),
            ("Ретраи", "retries"),
            ("Балансировка", "load-balancing"),
            ("Circuit breaker", "circuit-breaker"),
            ("Backpressure", "backpressure"),
            ("Keep-alive", "keep-alive"),
            ("DNS", "dns"),
            ("TLS", "tls"),
        ),
    ),
    (
        "security",
        "Безопасность",
        (
            ("Аутентификация", "authentication"),
            ("Авторизация", "authorization"),
            ("Шифрование", "encryption"),
            ("Аудит", "audit"),
            ("Изоляция", "isolation"),
            ("Секреты", "secrets"),
            ("Rate limit", "rate-limit"),
            ("Инъекции", "injections"),
        ),
    ),
)

# Контрольные факты: точная строка -> относительный путь документа, где она лежит.
# Факты в `search/`, `security/`, `storage/` находятся ЗА пределами первой страницы
# L0 при `LAB03_PAGE_SIZE=10` (первые 10 документов — `agents/` и начало `networking/`).
CONTROL_FACTS: tuple[tuple[str, str], ...] = (
    (
        "FACT-CONTROL: кворум репликации требует строгого большинства узлов",
        "storage/07-quorum.md",
    ),
    (
        "FACT-CONTROL: гибридный поиск объединяет BM25 и векторное ранжирование",
        "search/04-hybrid.md",
    ),
    (
        "FACT-CONTROL: векторный поиск требует размерности dense_vector, равной модели эмбеддингов",
        "search/03-vector-search.md",
    ),
    (
        "FACT-CONTROL: rate limit защищает сервис от исчерпания ресурсов",
        "security/07-rate-limit.md",
    ),
    (
        "FACT-CONTROL: реранжирование кросс-энкодером дороже по задержке",
        "search/05-reranking.md",
    ),
    (
        "FACT-CONTROL: делегирование субагенту сохраняет отдельный контекст",
        "agents/04-delegation.md",
    ),
    (
        "FACT-CONTROL: снапшот фиксирует согласованное состояние индекса",
        "storage/04-snapshots.md",
    ),
    (
        "FACT-CONTROL: пагинация ограничивает ответ, но не общий результат",
        "search/08-pagination.md",
    ),
)

# Семантические парафразы тех же идей (проверка векторного поиска).
PARAPHRASES: tuple[str, ...] = (
    "Смысл близок к ранжированию по релевантности, но выражен иначе.",
    "Это утверждение перефразирует идею, не совпадая дословно.",
    "Формулировка отличается, но тема та же.",
)


def _relative_document_path(theme_slug: str, index: int, topic_slug: str) -> str:
    """Относительный путь документа внутри корпуса."""
    return f"{theme_slug}/{index:02d}-{topic_slug}.md"


def _build_document_text(
    theme_title: str,
    topic_title: str,
    index: int,
    fact: str | None,
    related: str,
    related_title: str,
) -> str:
    """Собрать текст одного документа с секциями, фактами и кросс-ссылкой.

    Каждая секция — 1–2 абзаца: так документ даёт больше L2-фрагментов, а корпус
    уверенно перешагивает порог «≥200 фрагментов».
    """
    sections: list[tuple[str, list[str]]] = [
        (
            "Обзор",
            [
                f"Документ {index} темы «{theme_title}» описывает «{topic_title}». "
                f"Раздел вводит понятие и его место в системе.",
                f"Ключевой термин раздела: {topic_title.lower()}. "
                f"Далее рассматриваются механизм, параметры и практические примеры.",
            ],
        ),
        (
            "Детали",
            [
                f"В деталях рассматривается {topic_title.lower()}: механизм, параметры и "
                f"влияние на производительность.",
                f"Приведены примеры конфигурации и наблюдения из практики. "
                f"{PARAPHRASES[index % len(PARAPHRASES)]}",
            ],
        ),
        (
            "Ограничения",
            [
                f"Раздел перечисляет ограничения «{topic_title}»: границы применимости, "
                f"влияние на задержку и стоимость.",
                "Отмечены спорные утверждения, которые нельзя принимать без проверки, "
                "и условия, при которых подход перестаёт работать.",
            ],
        ),
        (
            "Связи",
            [
                f"Тема пересекается с документом «{related_title}» ({related}).",
                f"Смежные разделы: {theme_title.lower()}, надёжность, наблюдаемость.",
            ],
        ),
    ]
    blocks: list[str] = [f"# {theme_title}: {topic_title}"]
    for heading, paragraphs in sections:
        blocks.append(f"## {heading}")
        for position, paragraph in enumerate(paragraphs):
            blocks.append(paragraph)
            # Контрольный факт — отдельным абзацем в секции «Детали».
            if fact is not None and heading == "Детали" and position == 0:
                blocks.append(fact)
    return "\n\n".join(blocks) + "\n"


def _document_plan() -> list[tuple[str, str, str, str, str | None]]:
    """План корпуса: (относительный путь, заголовок, категория, текст, факт)."""
    fact_by_path = {path: fact for fact, path in CONTROL_FACTS}
    flat: list[tuple[str, str, str, str, str | None]] = []
    all_paths: list[tuple[str, str]] = []
    for theme_slug, theme_title, topics in THEMES:
        for index, (topic_title, topic_slug) in enumerate(topics, start=1):
            all_paths.append(
                (_relative_document_path(theme_slug, index, topic_slug), f"{theme_title}: {topic_title}")
            )
    for position, (theme_slug, theme_title, topics) in enumerate(THEMES):
        for index, (topic_title, topic_slug) in enumerate(topics, start=1):
            path = _relative_document_path(theme_slug, index, topic_slug)
            # Кросс-ссылка: следующий документ по кругу (кросс-документная связь).
            related_path, related_title = all_paths[(position * 8 + index) % len(all_paths)]
            if related_path == path:
                related_path, related_title = all_paths[(position * 8 + index + 1) % len(all_paths)]
            text = _build_document_text(
                theme_title, topic_title, index, fact_by_path.get(path), related_path, related_title
            )
            flat.append((path, f"{theme_title}: {topic_title}", theme_slug, text, fact_by_path.get(path)))
    return flat


def seed(root: Path) -> dict[str, int]:
    """Создать корпус в `root` (папка data) и вернуть метрики.

    Возвращает: документы, фрагменты L2, темы, число контрольных фактов.
    """
    root.mkdir(parents=True, exist_ok=True)
    plan = _document_plan()
    for relative_path, _title, _category, text, _fact in plan:
        target = root / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    levels = build_corpus_levels(root, CORPUS_ID)
    validate_levels(levels)
    return {
        "documents": len(levels.l0),
        "fragments": len(levels.l2),
        "themes": len(THEMES),
        "control_facts": len(CONTROL_FACTS),
    }


def build_manifest(root: Path) -> list[dict[str, str]]:
    """Замороженный листинг корпуса: document_id/path/title/hash по всем документам."""
    levels = build_corpus_levels(root, CORPUS_ID)
    return [
        {
            "document_id": doc.document_id,
            "path": doc.path,
            "title": doc.title,
            "hash": doc.content_hash,
        }
        for doc in levels.l0
    ]


def build_catalog(root: Path) -> dict[str, dict[str, str]]:
    """Lab 01-совместимый каталог: document_id -> поля `CatalogDocument`."""
    levels = build_corpus_levels(root, CORPUS_ID)
    catalog: dict[str, dict[str, str]] = {}
    for doc in levels.l0:
        catalog[doc.document_id] = {
            "document_id": doc.document_id,
            "original_path": doc.path,
            "current_path": doc.path,
            "title": doc.title,
            "category": doc.category,
            "content_hash": doc.content_hash,
            "indexing_status": "indexed",
        }
    return catalog


def write_metadata(root: Path, workspace: Path) -> dict[str, int]:
    """Записать `manifest.json` и `catalog.json` в `workspace`."""
    workspace.mkdir(parents=True, exist_ok=True)
    manifest = build_manifest(root)
    catalog = build_catalog(root)
    (workspace / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (workspace / "catalog.json").write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {"manifest": len(manifest), "catalog": len(catalog)}


def find_control_facts(root: Path) -> dict[str, str]:
    """Проверить, что все контрольные факты присутствуют в корпусе.

    Возвращает карту «факт -> относительный путь». Отсутствующий факт — ошибка.
    """
    found: dict[str, str] = {}
    for fact, relative_path in CONTROL_FACTS:
        text = (root / relative_path).read_text(encoding="utf-8")
        if fact not in text:
            raise ValueError(f"Контрольный факт не найден: {relative_path} :: {fact}")
        found[fact] = relative_path
    return found


if __name__ == "__main__":
    cfg = settings_for_lab(NAV_LAB)
    data_dir = cfg.workspace_root / "data"
    metrics = seed(data_dir)
    metadata = write_metadata(data_dir, cfg.workspace_root)
    facts = find_control_facts(data_dir)
    print(
        f"Корпус создан в {data_dir}: {metrics}; "
        f"manifest/catalog: {metadata}; контрольных фактов: {len(facts)}"
    )
