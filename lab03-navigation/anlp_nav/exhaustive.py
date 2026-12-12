"""M5 — полный перебор scope без top-k: покрытие, partial и resume.

`ExhaustiveScanner` — детерминированное ядро exhaustive-субагента. Оно:

1. фиксирует scope из L0 (папка или весь корпус);
2. регистрирует в durable-реестре **все** документы и **все** L2-фрагменты scope;
3. перебирает L2-части по порядку (путь документа, позиция), подтверждая каждую
   подстрокой (grep-семантика) и отмечая покрытие;
4. останавливается при исчерпании бюджета и возвращает `partial` с остатком;
5. `resume` продолжает с непокрытых фрагментов; `completed` — только когда покрыт
   весь scope.

Ранжирование, векторная фильтрация и `k` как лимит общего результата не используются:
перебор идёт по полному списку фрагментов, а не по top-k.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from beartype import beartype

from anlp_nav.registry import Coverage, CoverageRegistry, FindingRecord, RunStatus
from anlp_nav.search_tools import SearchBackend


@dataclass
class ScanResult:
    """Итог одного прохода перебора (может быть частичным)."""

    status: RunStatus
    processed_documents: int
    total_documents: int
    processed_fragments: int
    total_fragments: int
    remaining_fragments: list[str]
    findings: list[FindingRecord]
    coverage: Coverage
    used_top_k: bool = field(default=False)
    used_vector: bool = field(default=False)

    def to_dict(self) -> dict[str, object]:
        """JSON-совместимое представление результата."""
        return {
            "status": self.status,
            "processed_documents": self.processed_documents,
            "total_documents": self.total_documents,
            "processed_fragments": self.processed_fragments,
            "total_fragments": self.total_fragments,
            "remaining_fragments": self.remaining_fragments,
            "findings": [
                {
                    "text": finding.text,
                    "document_id": finding.document_id,
                    "fragment_id": finding.fragment_id,
                }
                for finding in self.findings
            ],
            "coverage": self.coverage.to_dict(),
            "used_top_k": self.used_top_k,
            "used_vector": self.used_vector,
        }


class ExhaustiveScanner:
    """Детерминированный полный перебор scope с durable-покрытием."""

    def __init__(self, backend: SearchBackend, registry: CoverageRegistry) -> None:
        self._backend = backend
        self._registry = registry

    @beartype
    def init_scope(self, task_id: str, *, scope: str | None = None) -> Coverage:
        """Зафиксировать scope из L0 и зарегистрировать все документы и L2-части."""
        self._registry.init_run(task_id, scope=scope or "")
        documents, _total, _cursor = self._backend.list_l0(
            page=1, page_size=1, complete=True, cursor=None
        )
        for document in documents:
            if not self._in_scope(document.path, scope):
                continue
            self._registry.register_document(task_id, document.document_id, path=document.path)
            for fragment in self._backend.fragments_of_document(document.document_id):
                self._registry.register_fragment(
                    task_id, fragment.fragment_id, fragment.document_id
                )
        cov = self._registry.coverage(task_id)
        return cov

    @beartype
    def scan(
        self,
        task_id: str,
        query: str,
        *,
        scope: str | None = None,
        max_fragments: int = 0,
    ) -> ScanResult:
        """Выполнить перебор (при первом вызове — зафиксировать scope).

        `max_fragments=0` — без лимита (весь scope). Иначе обрабатывается не больше
        `max_fragments` фрагментов, и при остатке статус — `partial`.
        """
        if self._registry.status(task_id) is None:
            self.init_scope(task_id, scope=scope)
        elif scope is not None and self._registry.scope(task_id) != (scope or ""):
            raise ValueError("Scope задачи уже зафиксирован и не совпадает")

        pending = self._pending_fragments(task_id)
        budget = max_fragments if max_fragments > 0 else len(pending)
        processed = 0
        for fragment_id in pending[:budget]:
            fragment = self._backend.get_fragment(fragment_id)
            if fragment is None:
                self._registry.mark_fragment_covered(task_id, fragment_id)
                continue
            if query == "" or query.lower() in fragment.text.lower():
                self._registry.add_finding(
                    task_id,
                    fragment.text,
                    document_id=fragment.document_id,
                    fragment_id=fragment.fragment_id,
                )
            self._registry.mark_fragment_covered(task_id, fragment_id)
            processed += 1
            self._maybe_cover_document(task_id, fragment.document_id)

        status: RunStatus = "completed" if self._registry.is_complete(task_id) else "partial"
        self._registry.set_status(task_id, status)
        coverage = self._registry.coverage(task_id)
        return self._build_result(task_id, status, processed, coverage)

    @beartype
    def resume(self, task_id: str, query: str, *, max_fragments: int = 0) -> ScanResult:
        """Продолжить перебор с непокрытых фрагментов (без сброса покрытия)."""
        if self._registry.status(task_id) is None:
            raise ValueError("Нет задачи для resume: сначала выполните scan")
        self._registry.set_status(task_id, "running")
        return self.scan(task_id, query, max_fragments=max_fragments)

    @beartype
    def coverage(self, task_id: str) -> Coverage:
        """Срез покрытия scope."""
        return self._registry.coverage(task_id)

    @beartype
    def _pending_fragments(self, task_id: str) -> list[str]:
        """Непокрытые фрагменты в детерминированном порядке (путь, позиция)."""
        coverage = self._registry.coverage(task_id)
        pending = list(coverage.uncovered_fragments)
        # Порядок: сначала документы по пути, внутри — по позиции фрагмента.
        def sort_key(fragment_id: str) -> tuple[str, int]:
            fragment = self._backend.get_fragment(fragment_id)
            if fragment is None:
                return ("", 0)
            return (fragment.path, fragment.position)

        return sorted(pending, key=sort_key)

    @beartype
    def _maybe_cover_document(self, task_id: str, document_id: str) -> None:
        """Отметить документ покрытым, если покрыты все его фрагменты."""
        fragments = self._backend.fragments_of_document(document_id)
        if fragments and all(
            self._registry.is_fragment_covered(task_id, fragment.fragment_id)
            for fragment in fragments
        ):
            self._registry.mark_document_covered(task_id, document_id)

    @beartype
    def _build_result(
        self, task_id: str, status: RunStatus, processed: int, coverage: Coverage
    ) -> ScanResult:
        """Собрать `ScanResult` из реестра."""
        findings = self._registry.findings(task_id)
        return ScanResult(
            status=status,
            processed_documents=coverage.documents_covered,
            total_documents=coverage.documents_total,
            processed_fragments=coverage.fragments_covered,
            total_fragments=coverage.fragments_total,
            remaining_fragments=coverage.uncovered_fragments,
            findings=findings,
            coverage=coverage,
        )

    @staticmethod
    @beartype
    def _in_scope(path: str, scope: str | None) -> bool:
        """Попадает ли путь документа в scope (папка/префикс)."""
        if scope is None or scope in ("", "*", "."):
            return True
        return path == scope or path.startswith(scope.rstrip("/") + "/")


__all__ = ["ExhaustiveScanner", "ScanResult"]
