"""Restore the original Lab 01 test-data set.

Creates `workspace/input/` (13 files, ≥3 topics, an empty and an ambiguous document,
two same-named readmes) and `workspace/incoming/` (two files to add during a
session). Used to make the runs reproducible.

Run: uv run python tests/seed_workspace.py
"""

from __future__ import annotations

from anlp_core.config import get_settings

FILES: dict[str, str] = {
    "input/search_basics.md": (
        "# Основы поиска\n\n"
        "Полнотекстовый поиск сопоставляет запрос пользователя с содержимым документов.\n"
        "Ключевые понятия: инвертированный индекс, токенизация, стемминг, ранжирование.\n\n"
        "Инвертированный индекс хранит отображение термин -> список документов и позиций.\n"
        "Это ядро любой поисковой системы: Elasticsearch, Lucene, Solr.\n\n"
        "Ранжирование BM25 учитывает частоту термина, длину документа и насыщение.\n"
        "Чем выше score, тем релевантнее документ запросу.\n"
    ),
    "input/search_ranking.md": (
        "# Ранжирование результатов\n\n"
        "BM25 — вероятностная модель ранжирования, используемая по умолчанию в Elasticsearch.\n"
        "Она лучше TF-IDF на коротких и длинных документах за счёт насыщения частоты.\n\n"
        "Факторы ранжирования: term frequency, inverse document frequency, длина поля.\n"
        "Настройка similarity позволяет сменить модель на TF-IDF или DFR.\n"
    ),
    "input/indexes_elastic.md": (
        "# Индексы в Elasticsearch\n\n"
        "Индекс — это логическое хранилище документов, разбитое на шарды.\n"
        "Mapping задаёт типы полей: text анализируется, keyword хранится как есть.\n\n"
        "Для точного поиска по идентификаторам используйте keyword.\n"
        "Для полнотекстового поиска — text с анализатором.\n"
        "Alias позволяет переключать физические индексы без изменения клиента.\n"
    ),
    "input/indexes_mapping.md": (
        "# Mapping и анализаторы\n\n"
        "Анализатор состоит из character filters, tokenizer и token filters.\n"
        "Стандартный анализатор разбивает текст по пробелам и приводит к нижнему регистру.\n\n"
        "Явный mapping предотвращает динамическое создание неверных типов полей.\n"
        "Поле indexed_at имеет тип date, excerpt_id — keyword для точного совпадения.\n"
    ),
    "input/projects/project_alpha.md": (
        "# Проект Alpha\n\n"
        "Цель: построить поисковый сервис по внутренней документации.\n"
        "Стек: Elasticsearch 8, Python, FastAPI.\n\n"
        "Этапы: сбор документов, индексация, поиск, ранжирование, обратная связь.\n"
        "Ответственный: команда поиска. Срок: конец квартала.\n"
    ),
    "input/projects/project_beta.md": (
        "# Проект Beta\n\n"
        "Цель: система рекомендаций на основе истории запросов.\n"
        "Использует векторные представления документов и запросов.\n\n"
        "Метрики: recall@10, MRR, покрытие каталога.\n"
        "Интеграция с поисковым сервисом Alpha через общий индекс.\n"
    ),
    "input/courses/nlp_intro.md": (
        "# Введение в NLP\n\n"
        "Обработка естественного языка изучает методы анализа текста.\n"
        "Базовые задачи: классификация, NER, машинный перевод, вопрос-ответ.\n\n"
        "Токенизация — первый шаг пайплайна. Эмбеддинги представляют слова векторами.\n"
        "Трансформеры доминируют в современных NLP-системах.\n"
    ),
    "input/courses/nlp_embeddings.md": (
        "# Эмбеддинги\n\n"
        "Эмбеддинг — плотный вектор фиксированной размерности, кодирующий смысл текста.\n"
        "Похожие по смыслу фрагменты имеют близкие векторы (косинусная близость).\n\n"
        "Векторный поиск дополняет лексический: находит совпадения по смыслу, а не по словам.\n"
        "Гибридный поиск объединяет BM25 и векторное ранжирование.\n"
    ),
    "input/meeting_notes.md": (
        "# Заметки встречи\n\n"
        "Обсудили план индексации документов в Elasticsearch.\n"
        "Решили начать с лексического поиска, векторный добавить позже.\n\n"
        "Задачи: настроить mapping, выбрать анализатор, определить выдержки.\n"
        "Следующая встреча — через неделю.\n"
    ),
    "input/ambiguous_mixed.md": (
        "# Заметка о поиске и проекте\n\n"
        "Этот документ касается и поиска, и проектов одновременно.\n"
        "С одной стороны, здесь описаны индексы и ранжирование.\n"
        "С другой — план проекта Gamma и его этапы.\n\n"
        "Неоднозначный пример для проверки классификации.\n"
    ),
    "input/projects/readme.md": (
        "# README проектов\n\n"
        "Список активных проектов и их краткое описание.\n"
        "Alpha — поиск, Beta — рекомендации, Gamma — аналитика.\n"
    ),
    "input/courses/readme.md": (
        "# README курсов\n\n"
        "Учебные материалы по NLP и поисковым системам.\n"
        "Курс intro и курс embeddings.\n"
    ),
    "incoming/vector_search.md": (
        "# Векторный поиск\n\n"
        "Векторный поиск находит ближайшие по смыслу документы в пространстве эмбеддингов.\n"
        "Используется ANN-алгоритм HNSW для быстрого приближённого поиска.\n\n"
        "Метрика близости — косинусная или евклидова. Индекс HNSW хранит граф соседей.\n"
    ),
    "incoming/ops_runbook.md": (
        "# Runbook эксплуатации\n\n"
        "Проверка здоровья кластера: GET _cluster/health, статус должен быть green или yellow.\n"
        "Перезапуск узла: остановить, дождаться перераспределения шардов, запустить.\n\n"
        "Мониторинг: следить за числом pending tasks и unassigned shards.\n"
    ),
}


def seed() -> None:
    """Create the source files and the empty marker file."""
    root = get_settings().workspace_root
    for rel, content in FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    (root / "input" / "empty_note.md").write_text("", encoding="utf-8")
    print(f"Source data created in {root}")


if __name__ == "__main__":
    seed()
