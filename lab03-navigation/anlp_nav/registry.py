"""Lab 03 durable coverage registry: what has been checked and what remains.

The pattern follows Lab 02's `StateStore`: one SQLite file, `check_same_thread=False` +
`isolation_level=None` (autocommit), WAL. The registry survives a process restart, so
an exhaustive scan can be resumed from where it stopped instead of starting over.

Data model:

- `runs` — a scan task: scope, status (`running|partial|completed`), time;
- `documents` — the scope's documents and their status (`pending|covered`);
- `fragments` — L2 fragments and their status (`pending|covered`);
- `findings` — the facts found, with a `document_id`/`fragment_id`/lines reference.

Key guarantee: `completed` is set only when **all** documents and fragments in the scope
are covered; a partial scan stays `partial` with an explicit remainder.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from beartype import beartype

# Scan statuses and the status of a single coverage unit.
RunStatus = Literal["running", "partial", "completed"]
UnitStatus = Literal["pending", "covered"]

RUN_STATUSES: tuple[RunStatus, ...] = ("running", "partial", "completed")


@beartype
def _now_iso() -> str:
    """The current time in ISO format (UTC)."""
    return datetime.now(UTC).isoformat()


@dataclass
class Coverage:
    """A scope coverage snapshot: documents and fragments (covered/uncovered)."""

    documents_total: int
    documents_covered: int
    fragments_total: int
    fragments_covered: int
    covered_documents: list[str]
    uncovered_documents: list[str]
    covered_fragments: list[str]
    uncovered_fragments: list[str]

    def to_dict(self) -> dict[str, object]:
        """A JSON-compatible view (without the full fragment lists)."""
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
    """A fact found, with a source reference."""

    finding_id: str
    text: str
    document_id: str
    fragment_id: str
    created_at: str


class CoverageRegistry:
    """A durable coverage registry for the exhaustive scan (SQLite)."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            str(db_path), check_same_thread=False, isolation_level=None
        )
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._init_schema()

    def _init_schema(self) -> None:
        """Create the registry tables (idempotent)."""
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

    # --- starting a scan ---

    @beartype
    def init_run(self, task_id: str, *, scope: str = "") -> None:
        """Create the scan record if it does not exist yet (status `running`)."""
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
        """Change the scan status (`running|partial|completed`)."""
        if status not in RUN_STATUSES:
            raise ValueError(f"Invalid scan status: {status}")
        self._conn.execute(
            "UPDATE runs SET status = ?, updated_at = ? WHERE task_id = ?",
            (status, _now_iso(), task_id),
        )
        self._conn.commit()

    @beartype
    def status(self, task_id: str) -> RunStatus | None:
        """The current scan status (or `None` if no scan was started)."""
        row = self._conn.execute(
            "SELECT status FROM runs WHERE task_id = ?", (task_id,)
        ).fetchone()
        if row is None:
            return None
        return str(row[0])  # type: ignore[return-value]

    @beartype
    def scope(self, task_id: str) -> str:
        """The scan scope (an empty string means the whole corpus)."""
        row = self._conn.execute(
            "SELECT scope FROM runs WHERE task_id = ?", (task_id,)
        ).fetchone()
        return "" if row is None else str(row[0])

    # --- registering scope units ---

    @beartype
    def register_document(self, task_id: str, document_id: str, *, path: str = "") -> None:
        """Register a scope document as `pending` (idempotent)."""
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
        """Register a scope L2 fragment as `pending` (idempotent)."""
        self._conn.execute(
            """
            INSERT OR IGNORE INTO fragments(task_id, fragment_id, document_id, status, checked_at)
            VALUES (?, ?, ?, 'pending', ?)
            """,
            (task_id, fragment_id, document_id, _now_iso()),
        )
        self._conn.commit()

    # --- coverage marks ---

    @beartype
    def mark_document_covered(self, task_id: str, document_id: str) -> None:
        """Mark a document as checked."""
        self._conn.execute(
            "UPDATE documents SET status = 'covered', checked_at = ?"
            " WHERE task_id = ? AND document_id = ?",
            (_now_iso(), task_id, document_id),
        )
        self._conn.commit()

    @beartype
    def mark_fragment_covered(self, task_id: str, fragment_id: str) -> None:
        """Mark a fragment as checked."""
        self._conn.execute(
            "UPDATE fragments SET status = 'covered', checked_at = ?"
            " WHERE task_id = ? AND fragment_id = ?",
            (_now_iso(), task_id, fragment_id),
        )
        self._conn.commit()

    @beartype
    def is_document_covered(self, task_id: str, document_id: str) -> bool:
        """Whether the document was checked before (for `resume`)."""
        row = self._conn.execute(
            "SELECT status FROM documents WHERE task_id = ? AND document_id = ?",
            (task_id, document_id),
        ).fetchone()
        return row is not None and str(row[0]) == "covered"

    @beartype
    def is_fragment_covered(self, task_id: str, fragment_id: str) -> bool:
        """Whether the fragment was checked before (for `resume`)."""
        row = self._conn.execute(
            "SELECT status FROM fragments WHERE task_id = ? AND fragment_id = ?",
            (task_id, fragment_id),
        ).fetchone()
        return row is not None and str(row[0]) == "covered"

    # --- findings ---

    @beartype
    def add_finding(
        self, task_id: str, text: str, *, document_id: str = "", fragment_id: str = ""
    ) -> str:
        """Add a fact found; return its id."""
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
        """All facts found for the task (in insertion order)."""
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

    # --- coverage ---

    @beartype
    def coverage(self, task_id: str) -> Coverage:
        """A coverage snapshot: covered/uncovered documents and fragments in the scope."""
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
        """Whether the whole scope is covered (every document and fragment checked)."""
        coverage = self.coverage(task_id)
        return (
            coverage.documents_total > 0
            and not coverage.uncovered_documents
            and not coverage.uncovered_fragments
        )

    @beartype
    def close(self) -> None:
        """Close the SQLite connection."""
        self._conn.close()


__all__ = [
    "Coverage",
    "CoverageRegistry",
    "FindingRecord",
    "RUN_STATUSES",
    "RunStatus",
    "UnitStatus",
]
