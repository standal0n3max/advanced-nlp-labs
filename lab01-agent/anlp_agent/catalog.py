"""Service document catalog: stable IDs, content hashes, indexing status.

The catalog lives separately from `data/` (`workspace/catalog.json`) and stores the
current paths. `document_id` is a UUID, not derived from the path, and survives a
`move`; `content_hash` is the hash of the content (not of the name or path).
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Any
from uuid import uuid4

from beartype import beartype

from anlp_core.config import Settings, get_settings
from anlp_core.paths import PathEscapeError, relative_to_root, safe_path
from anlp_core.schemas import CatalogDocument, IndexingStatus

# The agent may call catalog tools concurrently: without a lock, load-modify-save
# loses updates. One process-wide lock is enough.
_CATALOG_LOCK = threading.RLock()


@beartype
def content_hash(data: bytes) -> str:
    """SHA-256 of the file content."""
    return hashlib.sha256(data).hexdigest()


@beartype
def excerpt_id(document_id: str, digest: str, start_line: int, end_line: int) -> str:
    """Stable key for an excerpt within a document version (deduplication)."""
    raw = f"{document_id}:{digest}:{start_line}:{end_line}".encode()
    return hashlib.sha1(raw).hexdigest()


@beartype
def new_document_id() -> str:
    """A new stable document identifier."""
    return uuid4().hex


class Catalog:
    """Reads and writes `workspace/catalog.json`."""

    def __init__(self, settings: Settings | None = None, root_override: Path | None = None) -> None:
        self.settings = settings if settings is not None else get_settings()
        if root_override is not None:
            self.root = root_override
            self.path = root_override / "catalog.json"
        else:
            self.root = self.settings.workspace_root
            self.path = self.settings.catalog_path

    @beartype
    def load(self) -> dict[str, CatalogDocument]:
        """Load the catalog as a dict of document_id -> entry.

        An empty or missing file yields an empty catalog. Corrupt JSON does not
        break the tools: we return an empty catalog (the data is recoverable by
        re-indexing).
        """
        with _CATALOG_LOCK:
            if not self.path.exists():
                return {}
            text = self.path.read_text(encoding="utf-8").strip()
            if not text:
                return {}
            try:
                raw = json.loads(text)
            except json.JSONDecodeError:
                return {}
            return {doc_id: CatalogDocument.model_validate(item) for doc_id, item in raw.items()}

    @beartype
    def save(self, documents: dict[str, CatalogDocument]) -> None:
        """Write the catalog to disk atomically (through a temporary file)."""
        with _CATALOG_LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {doc_id: doc.model_dump() for doc_id, doc in documents.items()}
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            tmp.replace(self.path)

    @beartype
    def register(
        self,
        file_path: Path,
        *,
        title: str,
        category: str,
        original_path: str | None = None,
        status: IndexingStatus = "pending",
    ) -> CatalogDocument:
        """Add or update the entry for a file (by current path)."""
        with _CATALOG_LOCK:
            documents = self.load()
            current = relative_to_root(self.root, file_path)
            data = file_path.read_bytes()
            digest = content_hash(data)
            # Find an existing entry by current path (preserving document_id).
            existing = next(
                (doc for doc in documents.values() if doc.current_path == current), None
            )
            doc = CatalogDocument(
                document_id=existing.document_id if existing else new_document_id(),
                original_path=original_path
                or (existing.original_path if existing else current),
                current_path=current,
                title=title,
                category=category,
                content_hash=digest,
                indexing_status="empty" if not data else status,
            )
            documents[doc.document_id] = doc
            self.save(documents)
            return doc

    @beartype
    def update_path_after_move(
        self, document_id: str, new_path: Path
    ) -> CatalogDocument | None:
        """Update `current_path` after a move (ID and hash are preserved)."""
        with _CATALOG_LOCK:
            documents = self.load()
            doc = documents.get(document_id)
            if doc is None:
                return None
            updated = doc.model_copy(
                update={"current_path": relative_to_root(self.root, new_path)}
            )
            documents[document_id] = updated
            self.save(documents)
            return updated

    @beartype
    def set_status(self, document_id: str, status: IndexingStatus) -> None:
        """Update the document's indexing status."""
        with _CATALOG_LOCK:
            documents = self.load()
            doc = documents.get(document_id)
            if doc is None:
                return
            documents[document_id] = doc.model_copy(update={"indexing_status": status})
            self.save(documents)


def build_catalog_tools(
    settings: Settings | None = None, root_override: Path | None = None
) -> list[Any]:
    """Build the catalog-management tools for the agent.

    The catalog is maintained deterministically (UUID + content_hash), so
    `document_id` is not derived from the path and survives moves. `root_override`
    binds the tools to another lab's workspace (Lab 02/03).
    """
    from langchain_core.tools import tool

    cfg = settings if settings is not None else get_settings()
    catalog = Catalog(cfg, root_override=root_override)
    root = root_override if root_override is not None else cfg.workspace_root

    @tool
    def catalog_upsert(path: str, title: str, category: str) -> str:
        """Register/update a document in the catalog. Return document_id, content_hash, status."""
        try:
            target = safe_path(root, path, must_exist=True)
        except (PathEscapeError, FileNotFoundError, OSError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
        doc = catalog.register(target, title=title, category=category)
        return json.dumps({"ok": True, **doc.model_dump()}, ensure_ascii=False)

    @tool
    def catalog_update_path(document_id: str, new_path: str) -> str:
        """Update a document's current_path after a move (ID and hash are preserved)."""
        try:
            target = safe_path(root, new_path, must_exist=True)
        except (PathEscapeError, FileNotFoundError, OSError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
        doc = catalog.update_path_after_move(document_id, target)
        if doc is None:
            return json.dumps(
                {"ok": False, "error": f"document_id not found: {document_id}"},
                ensure_ascii=False,
            )
        return json.dumps({"ok": True, **doc.model_dump()}, ensure_ascii=False)

    @tool
    def catalog_set_status(document_id: str, status: str) -> str:
        """Update the indexing status: indexed | pending | error | empty."""
        if status not in ("indexed", "pending", "error", "empty"):
            return json.dumps(
                {"ok": False, "error": "invalid status"}, ensure_ascii=False
            )
        catalog.set_status(document_id, status)  # type: ignore[arg-type]
        return json.dumps({"ok": True, "document_id": document_id, "status": status}, ensure_ascii=False)

    @tool
    def catalog_list() -> str:
        """Show all catalog entries (document_id, paths, hash, status)."""
        documents = catalog.load()
        return json.dumps(
            {"ok": True, "documents": [doc.model_dump() for doc in documents.values()]},
            ensure_ascii=False,
        )

    @tool
    def file_hash(path: str) -> str:
        """Return the sha256 of the file content (for the content_hash field)."""
        try:
            target = safe_path(root, path, must_exist=True)
        except (PathEscapeError, FileNotFoundError, OSError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
        digest = content_hash(target.read_bytes())
        return json.dumps({"ok": True, "path": path, "content_hash": digest}, ensure_ascii=False)

    @tool
    def excerpt_key(document_id: str, content_hash_value: str, start_line: int, end_line: int) -> str:
        """Stable excerpt_id = sha1(document_id + content_hash + start_line + end_line)."""
        key = excerpt_id(document_id, content_hash_value, start_line, end_line)
        return json.dumps({"ok": True, "excerpt_id": key}, ensure_ascii=False)

    @tool
    def read_lines(path: str, start_line: int, end_line: int) -> str:
        """Read lines [start_line..end_line] inclusive (1-based) for an excerpt."""
        if start_line < 1 or end_line < start_line:
            return json.dumps({"ok": False, "error": "invalid line range"}, ensure_ascii=False)
        try:
            target = safe_path(root, path, must_exist=True)
        except (PathEscapeError, FileNotFoundError, OSError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
        lines = target.read_text(encoding="utf-8").splitlines()
        selected = lines[start_line - 1 : end_line]
        return json.dumps(
            {
                "ok": True,
                "path": path,
                "start_line": start_line,
                "end_line": end_line,
                "text": "\n".join(selected),
                "total_lines": len(lines),
            },
            ensure_ascii=False,
        )

    return [
        catalog_upsert,
        catalog_update_path,
        catalog_set_status,
        catalog_list,
        file_hash,
        excerpt_key,
        read_lines,
    ]
