"""Artifact store: full tool output on disk + a bounded excerpt.

We never hand a large full output to the model; we save it as an artifact and return
a short fragment, its size, an `artifact_id`, and how to read the rest
(`read_artifact`).

An artifact survives a process restart: metadata lives in SQLite, content in files
under `ARTIFACTS_DIR`.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from beartype import beartype


@dataclass
class Artifact:
    """An artifact record: metadata plus the path to the full content."""

    artifact_id: str
    path: str
    bytes: int
    sha256: str
    source_tool: str
    created_at: str


@beartype
def _now_iso() -> str:
    """The current time in ISO format (UTC)."""
    return datetime.now(UTC).isoformat()


class ArtifactStore:
    """Durable store of full tool outputs.

    Content lives in separate files under `root`; the index (id, path, size, sha256,
    source) lives in SQLite alongside. `read_artifact` returns a slice by line, so
    the model can read the "tail" beyond the excerpt.
    """

    def __init__(self, root: Path, *, index_path: Path | None = None) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.index_path = index_path if index_path is not None else root / "artifacts.sqlite"
        self._conn = sqlite3.connect(
            str(self.index_path), check_same_thread=False, isolation_level=None
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS artifacts (
                artifact_id TEXT PRIMARY KEY,
                path TEXT NOT NULL,
                bytes INTEGER NOT NULL,
                sha256 TEXT NOT NULL,
                source_tool TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        self._conn.commit()

    @beartype
    def save(self, content: str, *, source_tool: str) -> Artifact:
        """Save the full tool output and return its metadata."""
        artifact_id = uuid4().hex
        data = content.encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        path = self.root / f"{artifact_id}.txt"
        path.write_bytes(data)
        record = Artifact(
            artifact_id=artifact_id,
            path=str(path),
            bytes=len(data),
            sha256=digest,
            source_tool=source_tool,
            created_at=_now_iso(),
        )
        self._conn.execute(
            "INSERT INTO artifacts(artifact_id, path, bytes, sha256, source_tool, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                record.artifact_id,
                record.path,
                record.bytes,
                record.sha256,
                record.source_tool,
                record.created_at,
            ),
        )
        self._conn.commit()
        return record

    @beartype
    def get(self, artifact_id: str) -> Artifact | None:
        """Find an artifact by id."""
        row = self._conn.execute(
            "SELECT artifact_id, path, bytes, sha256, source_tool, created_at"
            " FROM artifacts WHERE artifact_id = ?",
            (artifact_id,),
        ).fetchone()
        if row is None:
            return None
        return Artifact(*row)

    @beartype
    def read_range(self, artifact_id: str, start: int, end: int) -> str:
        """Read lines [start..end] (1-based) of the artifact's full output.

        `start <= 0` means "from the beginning", `end <= 0` means "to the end".
        """
        record = self.get(artifact_id)
        if record is None:
            return f"ERROR: artifact not found: {artifact_id}"
        lines = Path(record.path).read_text(encoding="utf-8").splitlines()
        first = max(1, start) if start > 0 else 1
        last = end if end > 0 else len(lines)
        selected = lines[first - 1 : last]
        return json.dumps(
            {
                "artifact_id": artifact_id,
                "start_line": first,
                "end_line": min(last, len(lines)),
                "total_lines": len(lines),
                "text": "\n".join(selected),
            },
            ensure_ascii=False,
        )

    @beartype
    def close(self) -> None:
        """Close the index connection."""
        self._conn.close()
