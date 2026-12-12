"""Durable-реестр покрытия Lab 03 (M5): что проверено, а что осталось.

Паттерн — как `StateStore` Lab 02: один SQLite-файл, `check_same_thread=False` +
`isolation_level=None` (autocommit), WAL. Реестр переживает рестарт процесса, поэтому
exhaustive-обход можно продолжить (`resume`) с того же места, а не начинать заново.

Модель данных:

- `runs` — задача обхода: scope, статус (`running|partial|completed`), время;
- `documents` — документы scope и их статус (`pending|covered`);
- `fragments` — L2-фрагменты и их статус (`pending|covered`);
- `findings` — найденные факты со ссылкой на `document_id`/`fragment_id`/строки.

Ключевая гарантия: `completed` выставляется только когда покрыты **все** документы и
фрагменты scope; частичный обход остаётся `partial` с явным остатком.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from beartype import beartype

# Статусы обхода и статусы отдельной единицы покрытия.
RunStatus = Literal["running", "partial", "completed"]
UnitStatus = Literal["pending", "covered"]

RUN_STATUSES: tuple[RunStatus, ...] = ("running", "partial", "completed")


@beartype
def _now_iso() -> str:
    """Текущее время в ISO-формате (UTC)."""
    return datetime.now(UTC).isoformat()


@dataclass
class Coverage:
    """Срез покрытия scope: документы и фрагменты (covered/uncovered)."""

    documents_total: int
    documents_covered: int
    fragments_total: int
    fragments_covered: int
    covered_documents: list[str]
    uncovered_documents: list[str]
    covered_fragments: list[str]
    uncovered_fragments: list[str]

    def to_dict(self) -> dict[str, object]:
        """JSON-совместимое представление (без полных списков фрагментов)."""
        return {
            "documents_total": self.documents_total,
            "documents_covered": self.documents_covered,
            "fragments_total": self.fragments_total,
            "fragments_covered": self.fragments_covered,
            "covered_documents": self.covered_documents,
            "uncovered_documents": self.uncovered_documents,
            "covered_fragments": len(self.covered_fragments),
            "uncovered_fragments": len(self.uncovered_fragments),
        }


@dataclass
class FindingRecord:
    """Найденный факт со ссылкой на источник."""

    finding_id: str
    text: str
    document_id: str
    fragment_id: str
    created_at: str


class CoverageRegistry:
    """Durable-реестр покрытия exhaustive-обхода (SQLite)."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            str(db_path), check_same_thread=False, isolation_level=None
        )
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._init_schema()

    def _init_schema(self) -> None:
        """Создать таблицы реестра (идемпотентно)."""
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS runs (
                task_id TEXT PRIMARY KEY,
                scope TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'running',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS documents (
                task_id TEXT NOT NULL,
                document_id TEXT NOT NULL,
                path TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                checked_at TEXT NOT NULL,
                PRIMARY KEY (task_id, document_id)
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS fragments (
                task_id TEXT NOT NULL,
                fragment_id TEXT NOT NULL,
                document_id TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                checked_at TEXT NOT NULL,
                PRIMARY KEY (task_id, fragment_id)
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS findings (
                task_id TEXT NOT NULL,
                finding_id TEXT NOT NULL,
                text TEXT NOT NULL,
                document_id TEXT NOT NULL DEFAULT '',
                fragment_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                PRIMARY KEY (task_id, finding_id)
            )
            """
        )
        self._conn.commit()

    # --- запуск обхода ---

    @beartype
    def init_run(self, task_id: str, *, scope: str = "") -> None:
        """Создать запись обхода, если её ещё нет (статус `running`)."""
        self._conn.execute(
            """
            INSERT OR IGNORE INTO runs(task_id, scope, status, created_at, updated_at)
            VALUES (?, ?, 'running', ?, ?)
            """,
            (task_id, scope, _now_iso(), _now_iso()),
        )
        self._conn.commit()

    @beartype
    def set_status(self, task_id: str, status: RunStatus) -> None:
        """Сменить статус обхода (`running|partial|completed`)."""
        if status not in RUN_STATUSES:
            raise ValueError(f"Недопустимый статус обхода: {status}")
        self._conn.execute(
            "UPDATE runs SET status = ?, updated_at = ? WHERE task_id = ?",
            (status, _now_iso(), task_id),
        )
        self._conn.commit()

    @beartype
    def status(self, task_id: str) -> RunStatus | None:
        """Текущий статус обхода (или `None`, если обход не заводили)."""
        row = self._conn.execute(
            "SELECT status FROM runs WHERE task_id = ?", (task_id,)
        ).fetchone()
        if row is None:
            return None
        return str(row[0])  # type: ignore[return-value]

    @beartype
    def scope(self, task_id: str) -> str:
        """Scope обхода (пустая строка — весь корпус)."""
        row = self._conn.execute(
            "SELECT scope FROM runs WHERE task_id = ?", (task_id,)
        ).fetchone()
        return "" if row is None else str(row[0])

    # --- регистрация единиц scope ---

    @beartype
    def register_document(self, task_id: str, document_id: str, *, path: str = "") -> None:
        """Зарегистрировать документ scope как `pending` (идемпотентно)."""
        self._conn.execute(
            """
            INSERT OR IGNORE INTO documents(task_id, document_id, path, status, checked_at)
            VALUES (?, ?, ?, 'pending', ?)
            """,
            (task_id, document_id, path, _now_iso()),
        )
        self._conn.commit()

    @beartype
    def register_fragment(
        self, task_id: str, fragment_id: str, document_id: str
    ) -> None:
        """Зарегистрировать L2-фрагмент scope как `pending` (идемпотентно)."""
        self._conn.execute(
            """
            INSERT OR IGNORE INTO fragments(task_id, fragment_id, document_id, status, checked_at)
            VALUES (?, ?, ?, 'pending', ?)
            """,
            (task_id, fragment_id, document_id, _now_iso()),
        )
        self._conn.commit()

    # --- отметки покрытия ---

    @beartype
    def mark_document_covered(self, task_id: str, document_id: str) -> None:
        """Отметить документ проверенным."""
        self._conn.execute(
            "UPDATE documents SET status = 'covered', checked_at = ?"
            " WHERE task_id = ? AND document_id = ?",
            (_now_iso(), task_id, document_id),
        )
        self._conn.commit()

    @beartype
    def mark_fragment_covered(self, task_id: str, fragment_id: str) -> None:
        """Отметить фрагмент проверенным."""
        self._conn.execute(
            "UPDATE fragments SET status = 'covered', checked_at = ?"
            " WHERE task_id = ? AND fragment_id = ?",
            (_now_iso(), task_id, fragment_id),
        )
        self._conn.commit()

    @beartype
    def is_document_covered(self, task_id: str, document_id: str) -> bool:
        """Проверен ли документ ранее (для `resume`)."""
        row = self._conn.execute(
            "SELECT status FROM documents WHERE task_id = ? AND document_id = ?",
            (task_id, document_id),
        ).fetchone()
        return row is not None and str(row[0]) == "covered"

    @beartype
    def is_fragment_covered(self, task_id: str, fragment_id: str) -> bool:
        """Проверен ли фрагмент ранее (для `resume`)."""
        row = self._conn.execute(
            "SELECT status FROM fragments WHERE task_id = ? AND fragment_id = ?",
            (task_id, fragment_id),
        ).fetchone()
        return row is not None and str(row[0]) == "covered"

    # --- факты ---

    @beartype
    def add_finding(
        self, task_id: str, text: str, *, document_id: str = "", fragment_id: str = ""
    ) -> str:
        """Добавить найденный факт; вернуть его id."""
        finding_id = uuid4().hex
        self._conn.execute(
            """
            INSERT INTO findings(task_id, finding_id, text, document_id, fragment_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (task_id, finding_id, text, document_id, fragment_id, _now_iso()),
        )
        self._conn.commit()
        return finding_id

    @beartype
    def findings(self, task_id: str) -> list[FindingRecord]:
        """Все найденные факты задачи (в порядке добавления)."""
        rows = self._conn.execute(
            "SELECT finding_id, text, document_id, fragment_id, created_at"
            " FROM findings WHERE task_id = ? ORDER BY created_at, finding_id",
            (task_id,),
        ).fetchall()
        return [
            FindingRecord(
                finding_id=str(row[0]),
                text=str(row[1]),
                document_id=str(row[2]),
                fragment_id=str(row[3]),
                created_at=str(row[4]),
            )
            for row in rows
        ]

    # --- покрытие ---

    @beartype
    def coverage(self, task_id: str) -> Coverage:
        """Срез покрытия: покрытые/непокрытые документы и фрагменты scope."""
        documents = self._conn.execute(
            "SELECT document_id, status FROM documents WHERE task_id = ?"
            " ORDER BY document_id",
            (task_id,),
        ).fetchall()
        fragments = self._conn.execute(
            "SELECT fragment_id, status FROM fragments WHERE task_id = ?"
            " ORDER BY fragment_id",
            (task_id,),
        ).fetchall()
        covered_documents = [str(row[0]) for row in documents if str(row[1]) == "covered"]
        uncovered_documents = [str(row[0]) for row in documents if str(row[1]) != "covered"]
        covered_fragments = [str(row[0]) for row in fragments if str(row[1]) == "covered"]
        uncovered_fragments = [str(row[0]) for row in fragments if str(row[1]) != "covered"]
        return Coverage(
            documents_total=len(documents),
            documents_covered=len(covered_documents),
            fragments_total=len(fragments),
            fragments_covered=len(covered_fragments),
            covered_documents=covered_documents,
            uncovered_documents=uncovered_documents,
            covered_fragments=covered_fragments,
            uncovered_fragments=uncovered_fragments,
        )

    @beartype
    def is_complete(self, task_id: str) -> bool:
        """Покрыт ли весь scope (все документы и фрагменты проверены)."""
        coverage = self.coverage(task_id)
        return (
            coverage.documents_total > 0
            and not coverage.uncovered_documents
            and not coverage.uncovered_fragments
        )

    @beartype
    def close(self) -> None:
        """Закрыть соединение с SQLite."""
        self._conn.close()


__all__ = [
    "Coverage",
    "CoverageRegistry",
    "FindingRecord",
    "RUN_STATUSES",
    "RunStatus",
    "UnitStatus",
]
