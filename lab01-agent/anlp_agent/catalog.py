"""Сервисный каталог документов: стабильные ID, хэши содержимого, статус индексации.

Каталог лежит отдельно от `data/` (`workspace/catalog.json`) и хранит текущие пути.
`document_id` — UUID, не выводится из пути и переживает `move`; `content_hash` —
хэш содержимого (не имени/пути).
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

# Агент может вызывать инструменты каталога параллельно: без блокировки
# load-modify-save теряет обновления. Один общий замок на процесс достаточен.
_CATALOG_LOCK = threading.RLock()


@beartype
def content_hash(data: bytes) -> str:
    """SHA-256 содержимого файла."""
    return hashlib.sha256(data).hexdigest()


@beartype
def excerpt_id(document_id: str, digest: str, start_line: int, end_line: int) -> str:
    """Стабильный ключ выдержки внутри версии документа (дедупликация)."""
    raw = f"{document_id}:{digest}:{start_line}:{end_line}".encode()
    return hashlib.sha1(raw).hexdigest()


@beartype
def new_document_id() -> str:
    """Новый стабильный идентификатор документа."""
    return uuid4().hex


class Catalog:
    """Чтение и запись `workspace/catalog.json`."""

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
        """Загрузить каталог как словарь document_id -> запись.

        Пустой или отсутствующий файл — пустой каталог. Битый JSON не роняет
        инструменты: возвращаем пустой каталог (данные восстановимы переиндексацией).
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
        """Записать каталог на диск атомарно (через временный файл)."""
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
        """Добавить или обновить запись для файла (по текущему пути)."""
        with _CATALOG_LOCK:
            documents = self.load()
            current = relative_to_root(self.root, file_path)
            data = file_path.read_bytes()
            digest = content_hash(data)
            # Ищем существующую запись по текущему пути (сохраняем document_id).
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
        """Обновить `current_path` после перемещения (ID и hash сохраняются)."""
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
        """Обновить статус индексации документа."""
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
    """Собрать инструменты управления каталогом для агента.

    Каталог ведётся детерминированно (UUID + content_hash), чтобы `document_id`
    не выводился из пути и переживал перемещения. `root_override` позволяет
    привязать инструменты к рабочему пространству другой лабы (Lab 02/03).
    """
    from langchain_core.tools import tool

    cfg = settings if settings is not None else get_settings()
    catalog = Catalog(cfg, root_override=root_override)
    root = root_override if root_override is not None else cfg.workspace_root

    @tool
    def catalog_upsert(path: str, title: str, category: str) -> str:
        """Зарегистрировать/обновить документ в каталоге. Вернуть document_id, content_hash, статус."""
        try:
            target = safe_path(root, path, must_exist=True)
        except (PathEscapeError, FileNotFoundError, OSError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
        doc = catalog.register(target, title=title, category=category)
        return json.dumps({"ok": True, **doc.model_dump()}, ensure_ascii=False)

    @tool
    def catalog_update_path(document_id: str, new_path: str) -> str:
        """Обновить current_path документа после перемещения (ID и hash сохраняются)."""
        try:
            target = safe_path(root, new_path, must_exist=True)
        except (PathEscapeError, FileNotFoundError, OSError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
        doc = catalog.update_path_after_move(document_id, target)
        if doc is None:
            return json.dumps(
                {"ok": False, "error": f"document_id не найден: {document_id}"},
                ensure_ascii=False,
            )
        return json.dumps({"ok": True, **doc.model_dump()}, ensure_ascii=False)

    @tool
    def catalog_set_status(document_id: str, status: str) -> str:
        """Обновить статус индексации: indexed | pending | error | empty."""
        if status not in ("indexed", "pending", "error", "empty"):
            return json.dumps(
                {"ok": False, "error": "Недопустимый статус"}, ensure_ascii=False
            )
        catalog.set_status(document_id, status)  # type: ignore[arg-type]
        return json.dumps({"ok": True, "document_id": document_id, "status": status}, ensure_ascii=False)

    @tool
    def catalog_list() -> str:
        """Показать все записи каталога (document_id, пути, hash, статус)."""
        documents = catalog.load()
        return json.dumps(
            {"ok": True, "documents": [doc.model_dump() for doc in documents.values()]},
            ensure_ascii=False,
        )

    @tool
    def file_hash(path: str) -> str:
        """Вернуть sha256 содержимого файла (для поля content_hash)."""
        try:
            target = safe_path(root, path, must_exist=True)
        except (PathEscapeError, FileNotFoundError, OSError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
        digest = content_hash(target.read_bytes())
        return json.dumps({"ok": True, "path": path, "content_hash": digest}, ensure_ascii=False)

    @tool
    def excerpt_key(document_id: str, content_hash_value: str, start_line: int, end_line: int) -> str:
        """Стабильный excerpt_id = sha1(document_id + content_hash + start_line + end_line)."""
        key = excerpt_id(document_id, content_hash_value, start_line, end_line)
        return json.dumps({"ok": True, "excerpt_id": key}, ensure_ascii=False)

    @tool
    def read_lines(path: str, start_line: int, end_line: int) -> str:
        """Прочитать строки [start_line..end_line] включительно (1-based) для выдержки."""
        if start_line < 1 or end_line < start_line:
            return json.dumps({"ok": False, "error": "Неверный диапазон строк"}, ensure_ascii=False)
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
