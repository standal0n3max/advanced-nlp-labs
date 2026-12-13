"""Генератор компактного корпуса Lab 04 (детерминированный).

Lab 04 работает поверх корпуса Lab 03; для **трактуемого** реального прогона анализа
тем (LLM обходит L1 всех документов scope) корпус уменьшен до 12 документов
(4 темы × 3 документа) + отдельный файл новой темы для сценария роста. Формат
документов и метаданных — как в `lab03-navigation/tests/seed_corpus.py`
(`anlp_nav.levels.build_corpus_levels`), поэтому `document_id`/`fragment_id`
детерминированы и совместимы с Lab 03.

Пишет:

- файлы корпуса в `workspace/data/<тема>/<NN>-<slug>.md`;
- `workspace/manifest.json` — замороженный листинг (`document_id`, `path`, `title`,
  `hash`);
- `workspace/catalog.json` — Lab 01-совместимый каталог.

Запуск (из корня `advanced-nlp-labs/`):

    uv run python lab04-temporal/seed_lab04_corpus.py
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from beartype import beartype

from anlp_core.config import settings_for_lab
from anlp_nav.config import CORPUS_ID
from anlp_nav.levels import build_corpus_levels, validate_levels
from anlp_temporal.config import TEMPORAL_LAB

# 4 темы × 3 документа = 12 документов базового корпуса.
THEMES: tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...] = (
    (
        "storage",
        "Хранилища",
        (("Репликация", "replication"), ("Шардирование", "sharding"), ("Консистентность", "consistency")),
    ),
    (
        "search",
        "Поиск",
        (("Инвертированный индекс", "inverted-index"), ("Векторный поиск", "vector-search"), ("Гибрид", "hybrid")),
    ),
    (
        "agents",
        "Агенты",
        (("Планирование", "planning"), ("Память", "memory"), ("Инструменты", "tools")),
    ),
    (
        "reliability",
        "Надёжность",
        (("Таймауты", "timeouts"), ("Ретраи", "retries"), ("Circuit breaker", "circuit-breaker")),
    ),
)

# Файл новой темы для сценария роста корпуса (кладётся в `input/`, не в базовый корпус).
GROWTH_THEME = ("observability", "Наблюдаемость")
GROWTH_TOPIC = ("Трейсинг", "tracing")

CONTROL_FACTS: tuple[tuple[str, str], ...] = (
    ("FACT-CONTROL: кворум репликации требует строгого большинства узлов", "storage/01-replication.md"),
    ("FACT-CONTROL: гибридный поиск объединяет BM25 и векторное ранжирование", "search/03-hybrid.md"),
    ("FACT-CONTROL: circuit breaker размыкается после серии ошибок", "reliability/03-circuit-breaker.md"),
)

PARAPHRASES: tuple[str, ...] = (
    "Смысл близок к ранжированию по релевантности, но выражен иначе.",
    "Это утверждение перефразирует идею, не совпадая дословно.",
    "Формулировка отличается, но тема та же.",
)


@beartype
def _document_text(
    theme_title: str,
    topic_title: str,
    index: int,
    fact: str | None,
    related: str,
    related_title: str,
) -> str:
    """Собрать текст документа: 4 секции, контрольный факт, кросс-ссылка."""
    sections: list[tuple[str, list[str]]] = [
        (
            "Обзор",
            [
                f"Документ {index} темы «{theme_title}» описывает «{topic_title}»: понятие и его место в системе.",
                f"Ключевой термин: {topic_title.lower()}. Далее — механизм, параметры и примеры.",
            ],
        ),
        (
            "Детали",
            [
                f"В деталях рассматривается {topic_title.lower()}: механизм, параметры и влияние на производительность.",
                f"Приведены примеры конфигурации. {PARAPHRASES[index % len(PARAPHRASES)]}",
            ],
        ),
        (
            "Ограничения",
            [
                f"Раздел перечисляет ограничения «{topic_title}»: границы применимости, задержка, стоимость.",
                "Отмечены спорные утверждения, которые нельзя принимать без проверки.",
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
            if fact is not None and heading == "Детали" and position == 0:
                blocks.append(fact)
    return "\n\n".join(blocks) + "\n"


@beartype
def _document_plan() -> list[tuple[str, str, str, str, str | None]]:
    """План базового корпуса: (относительный путь, заголовок, категория, текст, факт)."""
    fact_by_path = {path: fact for fact, path in CONTROL_FACTS}
    flat_paths: list[tuple[str, str]] = []
    for theme_slug, theme_title, topics in THEMES:
        for index, (topic_title, topic_slug) in enumerate(topics, start=1):
            flat_paths.append((f"{theme_slug}/{index:02d}-{topic_slug}.md", f"{theme_title}: {topic_title}"))
    plan: list[tuple[str, str, str, str, str | None]] = []
    position = 0
    for theme_slug, theme_title, topics in THEMES:
        for index, (topic_title, topic_slug) in enumerate(topics, start=1):
            path = f"{theme_slug}/{index:02d}-{topic_slug}.md"
            related_path, related_title = flat_paths[(position + 1) % len(flat_paths)]
            text = _document_text(theme_title, topic_title, index, fact_by_path.get(path), related_path, related_title)
            plan.append((path, f"{theme_title}: {topic_title}", theme_slug, text, fact_by_path.get(path)))
            position += 1
    return plan


@beartype
def growth_document() -> tuple[str, str]:
    """Текст и относительный путь файла новой темы (для сценария роста корпуса)."""
    theme_slug, theme_title = GROWTH_THEME
    topic_title, topic_slug = GROWTH_TOPIC
    path = f"{theme_slug}/01-{topic_slug}.md"
    text = _document_text(theme_title, topic_title, 1, None, "search/02-vector-search.md", "Поиск: Векторный поиск")
    return path, text


@beartype
def clear_corpus(data_dir: Path) -> None:
    """Удалить прежние документы корпуса, сохранив служебную папку `_reports/`."""
    if not data_dir.exists():
        return
    for child in data_dir.iterdir():
        if child.name in ("_reports", ".gitkeep"):
            continue
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()


@beartype
def seed() -> dict[str, int]:
    """Создать базовый корпус Lab 04 и записать manifest/catalog. Вернуть метрики."""
    cfg = settings_for_lab(TEMPORAL_LAB)
    data_dir = cfg.workspace_root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    clear_corpus(data_dir)
    plan = _document_plan()
    for relative_path, _title, _category, text, _fact in plan:
        target = data_dir / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    levels = build_corpus_levels(data_dir, CORPUS_ID)
    validate_levels(levels)
    manifest = [
        {"document_id": doc.document_id, "path": doc.path, "title": doc.title, "hash": doc.content_hash}
        for doc in levels.l0
    ]
    catalog = {
        doc.document_id: {
            "document_id": doc.document_id,
            "original_path": doc.path,
            "current_path": doc.path,
            "title": doc.title,
            "category": doc.category,
            "content_hash": doc.content_hash,
            "indexing_status": "indexed",
        }
        for doc in levels.l0
    }
    (cfg.workspace_root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (cfg.workspace_root / "catalog.json").write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {"documents": len(levels.l0), "fragments": len(levels.l2), "themes": len(THEMES)}


if __name__ == "__main__":
    metrics = seed()
    cfg = settings_for_lab(TEMPORAL_LAB)
    print(f"Корпус Lab 04 создан в {cfg.workspace_root / 'data'}: {metrics}")
