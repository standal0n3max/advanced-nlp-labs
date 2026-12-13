"""The deterministic synthetic corpus generator for Lab 03.

The corpus has >=40 documents, >=200 L2 fragments, several topic folders, exact terms plus
semantic paraphrases plus cross-document links, control facts (including **beyond the first
page** of results), and a finite scope for the full scan.

The generator writes:

- the corpus files themselves to `workspace/data/<topic>/<NN>-<slug>.md`;
- `workspace/manifest.json` — a frozen listing (`document_id`, `path`, `title`, `hash`)
  for reproducibility and as the Lab 04 input;
- `workspace/catalog.json` — a Lab 01-compatible catalog (`CatalogDocument`).

`document_id` is derived deterministically from the relative path
(`anlp_nav.levels.default_document_id`), so a rerun yields the same corpus, the same IDs,
and the same `fragment_id`s — re-ingestion creates no duplicates.

Run (from the `advanced-nlp-labs/` root):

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

# --- Corpus description: 5 topics x 8 documents = 40 documents ---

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

# Control facts: the exact line -> the relative path of the document that contains it.
# Facts in `search/`, `security/`, and `storage/` lie BEYOND the first L0 page at
# `LAB03_PAGE_SIZE=10` (the first 10 documents are `agents/` and the start of `networking/`).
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

# Semantic paraphrases of the same ideas (for vector-search testing).
PARAPHRASES: tuple[str, ...] = (
    "Смысл близок к ранжированию по релевантности, но выражен иначе.",
    "Это утверждение перефразирует идею, не совпадая дословно.",
    "Формулировка отличается, но тема та же.",
)


def _relative_document_path(theme_slug: str, index: int, topic_slug: str) -> str:
    """The relative path of a document inside the corpus."""
    return f"{theme_slug}/{index:02d}-{topic_slug}.md"


def _build_document_text(
    theme_title: str,
    topic_title: str,
    index: int,
    fact: str | None,
    related: str,
    related_title: str,
) -> str:
    """Assemble the text of one document with sections, facts, and a cross-reference.

    Each section has 1-2 paragraphs, so a document yields more L2 fragments and the corpus
    comfortably clears the ">=200 fragments" threshold.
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
            # The control fact becomes its own paragraph in the "Детали" section.
            if fact is not None and heading == "Детали" and position == 0:
                blocks.append(fact)
    return "\n\n".join(blocks) + "\n"


def _document_plan() -> list[tuple[str, str, str, str, str | None]]:
    """The corpus plan: (relative path, title, category, text, fact)."""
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
            # Cross-reference: the next document around the ring (a cross-document link).
            related_path, related_title = all_paths[(position * 8 + index) % len(all_paths)]
            if related_path == path:
                related_path, related_title = all_paths[(position * 8 + index + 1) % len(all_paths)]
            text = _build_document_text(
                theme_title, topic_title, index, fact_by_path.get(path), related_path, related_title
            )
            flat.append((path, f"{theme_title}: {topic_title}", theme_slug, text, fact_by_path.get(path)))
    return flat


def seed(root: Path) -> dict[str, int]:
    """Create the corpus in `root` (the data folder) and return metrics.

    Returns: documents, L2 fragments, topics, and the number of control facts.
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
    """A frozen corpus listing: document_id/path/title/hash for every document."""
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
    """A Lab 01-compatible catalog: document_id -> `CatalogDocument` fields."""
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
    """Write `manifest.json` and `catalog.json` into `workspace`."""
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
    """Check that every control fact is present in the corpus.

    Returns a "fact -> relative path" map. A missing fact is an error.
    """
    found: dict[str, str] = {}
    for fact, relative_path in CONTROL_FACTS:
        text = (root / relative_path).read_text(encoding="utf-8")
        if fact not in text:
            raise ValueError(f"Control fact not found: {relative_path} :: {fact}")
        found[fact] = relative_path
    return found


if __name__ == "__main__":
    cfg = settings_for_lab(NAV_LAB)
    data_dir = cfg.workspace_root / "data"
    metrics = seed(data_dir)
    metadata = write_metadata(data_dir, cfg.workspace_root)
    facts = find_control_facts(data_dir)
    print(
        f"Corpus created in {data_dir}: {metrics}; "
        f"manifest/catalog: {metadata}; control facts: {len(facts)}"
    )
