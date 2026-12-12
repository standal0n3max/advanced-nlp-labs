"""Lab 04 — Temporal: авто-ингест новых файлов и отчёты по темам.

Пакет `anlp_temporal` надёжно координирует две задачи поверх Lab 01–03:

- **Task 1 (авто-ингест):** детектор замечает завершённые новые файлы в
  `workspace/input/` и запускает Temporal Workflow, который вызывает ingestion-агент
  Lab 03 (`anlp_nav.ingest.run_ingestion`);
- **Task 2 (отчёты по темам):** Temporal Schedule запускает Workflow анализа тем и
  публикует отдельный документ-отчёт на L0 (`workspace/data/_reports/`).

Прогон 1 (M0 + M1) реализует только каркас пакета и детерминированное ядро
детектора — без Temporal Service, LLM и сети.
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.1.0"
