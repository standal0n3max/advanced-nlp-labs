"""Lab 02 task state: status, URL queue, operation keys, evidence.

Data contract:
- `TaskState` holds the goal, topic, status (`queued|running|paused|completed|failed|cancelled`),
  plan, progress, and summary;
- the URL queue holds `pending|running|done|error` with the selection/rejection reason,
  HTTP status, final URL, bytes, redirects, retries, and the cache flag;
- `OperationKeys` holds the operation keys for idempotency: repeating a key creates no
  second artifact/excerpt and does not re-download unchanged content;
- `search_queries` holds the search query history;
- `processed_ranges` holds the processed document line ranges;
- `evidence` holds verifiable facts with a source reference.

Everything lives in one SQLite file (`runtime/task_state.sqlite`) and survives a
process restart. `StateStore` is a simple wrapper over sqlite3 with no inheritance.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from beartype import beartype

# Task statuses and URL queue statuses.
TaskStatus = Literal["queued", "running", "paused", "completed", "failed", "cancelled"]
UrlStatus = Literal["pending", "running", "done", "error"]

TASK_STATUSES: tuple[TaskStatus, ...] = (
    "queued",
    "running",
    "paused",
    "completed",
    "failed",
    "cancelled",
)
URL_STATUSES: tuple[UrlStatus, ...] = ("pending", "running", "done", "error")

# Allowed transitions of the task state machine.
_ALLOWED_TRANSITIONS: dict[TaskStatus, tuple[TaskStatus, ...]] = {
    "queued": ("running", "paused", "cancelled", "failed"),
    "running": ("paused", "completed", "failed", "cancelled"),
    "paused": ("running", "cancelled", "failed", "completed"),
    "completed": (),
    "failed": ("running",),
    "cancelled": ("running",),
}


@beartype
def _now_iso() -> str:
    """The current time in ISO format (UTC)."""
    return datetime.now(UTC).isoformat()


@beartype
def can_transition(current: TaskStatus, target: TaskStatus) -> bool:
    """Whether a task status transition is allowed (unfinished work is not marked completed)."""
    if current == target:
        return True
    return target in _ALLOWED_TRANSITIONS[current]


@dataclass
class UrlRecord:
    """A URL queue record accounting for selection, redirects, retries, and cache."""

    url: str
    status: UrlStatus
    discovered_query: str
    selected: bool
    reject_reason: str
    http_status: int
    final_url: str
    bytes: int
    redirects: int
    retries: int
    cache_hit: bool


@dataclass
class TaskStateRecord:
    """A snapshot of task state (without lists — those are in separate tables)."""

    task_id: str
    goal: str
    topic: str
    status: TaskStatus
    plan: str
    progress: str
    summary: str
    updated_at: str


class StateStore:
    """SQLite store of task state, the URL queue, and operation keys.

    One file per task (or per task set). All methods are idempotent where the
    contract requires it (`mark_operation`, `add_url`).
    """

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: the graph tools run in a worker thread while
        # StateStore is created in the main one. isolation_level=None (autocommit)
        # removes the shared transaction: parallel tool calls of one step write one
        # statement each, so "cannot commit - no transaction is active" does not occur.
        self._conn = sqlite3.connect(
            str(db_path), check_same_thread=False, isolation_level=None
        )
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._init_schema()

    def _init_schema(self) -> None:
        """Create the state, queue, keys, and facts tables (idempotent)."""
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS task_state (
                task_id TEXT PRIMARY KEY,
                goal TEXT NOT NULL DEFAULT '',
                topic TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'queued',
                plan TEXT NOT NULL DEFAULT '',
                progress TEXT NOT NULL DEFAULT '',
                summary TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS url_queue (
                task_id TEXT NOT NULL,
                url TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                discovered_query TEXT NOT NULL DEFAULT '',
                selected INTEGER NOT NULL DEFAULT 0,
                reject_reason TEXT NOT NULL DEFAULT '',
                http_status INTEGER NOT NULL DEFAULT 0,
                final_url TEXT NOT NULL DEFAULT '',
                bytes INTEGER NOT NULL DEFAULT 0,
                redirects INTEGER NOT NULL DEFAULT 0,
                retries INTEGER NOT NULL DEFAULT 0,
                cache_hit INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (task_id, url)
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS operation_keys (
                task_id TEXT NOT NULL,
                key TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (task_id, key)
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS search_queries (
                task_id TEXT NOT NULL,
                query TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (task_id, query)
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS processed_ranges (
                task_id TEXT NOT NULL,
                document_id TEXT NOT NULL,
                start_line INTEGER NOT NULL,
                end_line INTEGER NOT NULL,
                content_hash TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                PRIMARY KEY (task_id, document_id, start_line, end_line)
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS evidence (
                task_id TEXT NOT NULL,
                evidence_id TEXT NOT NULL,
                text TEXT NOT NULL,
                source TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (task_id, evidence_id)
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS errors (
                task_id TEXT NOT NULL,
                error_id TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (task_id, error_id)
            )
            """
        )
        self._conn.commit()

    # --- task state ---

    @beartype
    def init_task(self, task_id: str, *, goal: str = "", topic: str = "") -> None:
        """Create the task record if it does not exist yet (status `queued`)."""
        self._conn.execute(
            """
            INSERT OR IGNORE INTO task_state(task_id, goal, topic, status, updated_at)
            VALUES (?, ?, ?, 'queued', ?)
            """,
            (task_id, goal, topic, _now_iso()),
        )
        self._conn.commit()

    @beartype
    def state(self, task_id: str) -> TaskStateRecord | None:
        """Read the task state."""
        row = self._conn.execute(
            "SELECT task_id, goal, topic, status, plan, progress, summary, updated_at"
            " FROM task_state WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        if row is None:
            return None
        return TaskStateRecord(*row)

    @beartype
    def set_status(self, task_id: str, status: TaskStatus) -> bool:
        """Change the task status, validating the transition."""
        current = self.state(task_id)
        if current is None:
            self.init_task(task_id)
            current = self.state(task_id)
        assert current is not None
        if not can_transition(current.status, status):
            return False
        self._conn.execute(
            "UPDATE task_state SET status = ?, updated_at = ? WHERE task_id = ?",
            (status, _now_iso(), task_id),
        )
        self._conn.commit()
        return True

    @beartype
    def update_fields(
        self,
        task_id: str,
        *,
        goal: str | None = None,
        topic: str | None = None,
        plan: str | None = None,
        progress: str | None = None,
        summary: str | None = None,
    ) -> None:
        """Update the task's text fields (only those passed)."""
        updates: dict[str, str] = {}
        if goal is not None:
            updates["goal"] = goal
        if topic is not None:
            updates["topic"] = topic
        if plan is not None:
            updates["plan"] = plan
        if progress is not None:
            updates["progress"] = progress
        if summary is not None:
            updates["summary"] = summary
        if not updates:
            return
        columns = ", ".join(f"{name} = ?" for name in updates)
        self._conn.execute(
            f"UPDATE task_state SET {columns}, updated_at = ? WHERE task_id = ?",
            (*updates.values(), _now_iso(), task_id),
        )
        self._conn.commit()

    # --- operation keys (idempotency) ---

    @beartype
    def mark_operation(self, task_id: str, key: str) -> bool:
        """Mark an operation key. `True` if the key is new, `False` if it repeats."""
        cursor = self._conn.execute(
            "INSERT OR IGNORE INTO operation_keys(task_id, key, created_at) VALUES (?, ?, ?)",
            (task_id, key, _now_iso()),
        )
        self._conn.commit()
        return cursor.rowcount > 0

    @beartype
    def has_operation(self, task_id: str, key: str) -> bool:
        """Whether the operation key was marked before."""
        row = self._conn.execute(
            "SELECT 1 FROM operation_keys WHERE task_id = ? AND key = ?",
            (task_id, key),
        ).fetchone()
        return row is not None

    # --- search queries ---

    @beartype
    def add_search_query(self, task_id: str, query: str) -> bool:
        """Record a search query. `True` if the query is new."""
        cursor = self._conn.execute(
            "INSERT OR IGNORE INTO search_queries(task_id, query, created_at) VALUES (?, ?, ?)",
            (task_id, query, _now_iso()),
        )
        self._conn.commit()
        return cursor.rowcount > 0

    @beartype
    def search_queries(self, task_id: str) -> list[str]:
        """Search query history in insertion order."""
        rows = self._conn.execute(
            "SELECT query FROM search_queries WHERE task_id = ? ORDER BY created_at, query",
            (task_id,),
        ).fetchall()
        return [str(row[0]) for row in rows]

    # --- URL queue ---

    @beartype
    def add_url(self, task_id: str, url: str, *, discovered_query: str = "") -> bool:
        """Add a URL to the queue (pending). `True` if new, `False` if a duplicate."""
        now = _now_iso()
        cursor = self._conn.execute(
            """
            INSERT OR IGNORE INTO url_queue(
                task_id, url, status, discovered_query, created_at, updated_at
            ) VALUES (?, ?, 'pending', ?, ?, ?)
            """,
            (task_id, url, discovered_query, now, now),
        )
        self._conn.commit()
        return cursor.rowcount > 0

    @beartype
    def select_url(
        self, task_id: str, url: str, *, selected: bool, reason: str = ""
    ) -> None:
        """Record the decision on a URL: selected or rejected with a reason."""
        self._conn.execute(
            "UPDATE url_queue SET selected = ?, reject_reason = ?, updated_at = ?"
            " WHERE task_id = ? AND url = ?",
            (1 if selected else 0, reason, _now_iso(), task_id, url),
        )
        self._conn.commit()

    @beartype
    def update_url(
        self,
        task_id: str,
        url: str,
        *,
        status: UrlStatus,
        http_status: int = 0,
        final_url: str = "",
        bytes_count: int = 0,
        redirects: int = 0,
        retries: int = 0,
        cache_hit: bool = False,
    ) -> None:
        """Update the URL processing result (status, bytes, redirects, cache)."""
        self._conn.execute(
            """
            UPDATE url_queue SET status = ?, http_status = ?, final_url = ?, bytes = ?,
                redirects = ?, retries = ?, cache_hit = ?, updated_at = ?
            WHERE task_id = ? AND url = ?
            """,
            (
                status,
                http_status,
                final_url,
                bytes_count,
                redirects,
                retries,
                1 if cache_hit else 0,
                _now_iso(),
                task_id,
                url,
            ),
        )
        self._conn.commit()

    @beartype
    def url_record(self, task_id: str, url: str) -> UrlRecord | None:
        """Read the queue record by URL."""
        row = self._conn.execute(
            "SELECT url, status, discovered_query, selected, reject_reason, http_status,"
            " final_url, bytes, redirects, retries, cache_hit"
            " FROM url_queue WHERE task_id = ? AND url = ?",
            (task_id, url),
        ).fetchone()
        if row is None:
            return None
        return UrlRecord(
            url=str(row[0]),
            status=str(row[1]),  # type: ignore[arg-type]
            discovered_query=str(row[2]),
            selected=bool(row[3]),
            reject_reason=str(row[4]),
            http_status=int(row[5]),
            final_url=str(row[6]),
            bytes=int(row[7]),
            redirects=int(row[8]),
            retries=int(row[9]),
            cache_hit=bool(row[10]),
        )

    @beartype
    def queue(self, task_id: str, *, status: UrlStatus | None = None) -> list[UrlRecord]:
        """List queue records (optionally only those with the given status)."""
        if status is None:
            rows = self._conn.execute(
                "SELECT url FROM url_queue WHERE task_id = ? ORDER BY created_at, url",
                (task_id,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT url FROM url_queue WHERE task_id = ? AND status = ?"
                " ORDER BY created_at, url",
                (task_id, status),
            ).fetchall()
        records: list[UrlRecord] = []
        for row in rows:
            record = self.url_record(task_id, str(row[0]))
            if record is not None:
                records.append(record)
        return records

    @beartype
    def queue_counts(self, task_id: str) -> dict[str, int]:
        """Queue counters by status (pending/running/done/error)."""
        counts: dict[str, int] = {status: 0 for status in URL_STATUSES}
        rows = self._conn.execute(
            "SELECT status, COUNT(*) FROM url_queue WHERE task_id = ? GROUP BY status",
            (task_id,),
        ).fetchall()
        for row in rows:
            counts[str(row[0])] = int(row[1])
        return counts

    # --- processed ranges ---

    @beartype
    def add_range(
        self,
        task_id: str,
        document_id: str,
        start_line: int,
        end_line: int,
        *,
        content_hash: str = "",
    ) -> bool:
        """Record a processed range. `True` if the range is new."""
        cursor = self._conn.execute(
            """
            INSERT OR IGNORE INTO processed_ranges(
                task_id, document_id, start_line, end_line, content_hash, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (task_id, document_id, start_line, end_line, content_hash, _now_iso()),
        )
        self._conn.commit()
        return cursor.rowcount > 0

    @beartype
    def processed_ranges(self, task_id: str) -> list[tuple[str, int, int]]:
        """List processed ranges (document_id, start_line, end_line)."""
        rows = self._conn.execute(
            "SELECT document_id, start_line, end_line FROM processed_ranges"
            " WHERE task_id = ? ORDER BY created_at, document_id, start_line",
            (task_id,),
        ).fetchall()
        return [(str(row[0]), int(row[1]), int(row[2])) for row in rows]

    # --- evidence and errors ---

    @beartype
    def add_evidence(self, task_id: str, text: str, *, source: str) -> str:
        """Add a verifiable fact with a source reference; return its id."""
        evidence_id = uuid4().hex
        self._conn.execute(
            "INSERT INTO evidence(task_id, evidence_id, text, source, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (task_id, evidence_id, text, source, _now_iso()),
        )
        self._conn.commit()
        return evidence_id

    @beartype
    def evidence(self, task_id: str) -> list[dict[str, str]]:
        """List the task's facts (text, source)."""
        rows = self._conn.execute(
            "SELECT text, source FROM evidence WHERE task_id = ? ORDER BY created_at",
            (task_id,),
        ).fetchall()
        return [{"text": str(row[0]), "source": str(row[1])} for row in rows]

    @beartype
    def add_error(self, task_id: str, message: str) -> str:
        """Record a task error; return its id."""
        error_id = uuid4().hex
        self._conn.execute(
            "INSERT INTO errors(task_id, error_id, message, created_at) VALUES (?, ?, ?, ?)",
            (task_id, error_id, message, _now_iso()),
        )
        self._conn.commit()
        return error_id

    @beartype
    def errors(self, task_id: str) -> list[str]:
        """List the task's error messages."""
        rows = self._conn.execute(
            "SELECT message FROM errors WHERE task_id = ? ORDER BY created_at",
            (task_id,),
        ).fetchall()
        return [str(row[0]) for row in rows]

    @beartype
    def close(self) -> None:
        """Close the SQLite connection."""
        self._conn.close()
