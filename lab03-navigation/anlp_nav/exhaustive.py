"""A full scan of a scope without top-k: coverage, partial, and resume.

`ExhaustiveScanner` is the deterministic core of the exhaustive subagent. It:

1. fixes the scope from L0 (a folder or the whole corpus);
2. registers **every** document and **every** L2 fragment of the scope in the durable registry;
3. walks the L2 parts in order (document path, position), confirming each with a substring
   (grep semantics) and marking coverage;
4. stops when the budget is exhausted and returns `partial` with the remainder;
5. `resume` continues from the uncovered fragments; `completed` only once the whole scope
   is covered.

Ranking, vector filtering, and `k` as an overall result limit are not used: the scan goes
over the full fragment list, not a top-k.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from beartype import beartype

from anlp_nav.registry import Coverage, CoverageRegistry, FindingRecord, RunStatus
from anlp_nav.search_tools import SearchBackend


@dataclass
class ScanResult:
    """The result of one scan pass (possibly partial)."""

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
        """A JSON-compatible view of the result."""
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
    """A deterministic full scan of a scope with durable coverage."""

    def __init__(self, backend: SearchBackend, registry: CoverageRegistry) -> None:
        self._backend = backend
        self._registry = registry

    @beartype
    def init_scope(self, task_id: str, *, scope: str | None = None) -> Coverage:
        """Fix the scope from L0 and register every document and L2 part."""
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
        """Run the scan (fixing the scope on the first call).

        `max_fragments=0` means no limit (the whole scope). Otherwise no more than
        `max_fragments` fragments are processed, and with a remainder the status is `partial`.
        """
        if self._registry.status(task_id) is None:
            self.init_scope(task_id, scope=scope)
        elif scope is not None and self._registry.scope(task_id) != (scope or ""):
            raise ValueError("The task scope is already fixed and does not match")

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
        """Continue the scan from the uncovered fragments (without resetting coverage)."""
        if self._registry.status(task_id) is None:
            raise ValueError("No task to resume: run scan first")
        self._registry.set_status(task_id, "running")
        return self.scan(task_id, query, max_fragments=max_fragments)

    @beartype
    def coverage(self, task_id: str) -> Coverage:
        """A snapshot of scope coverage."""
        return self._registry.coverage(task_id)

    @beartype
    def _pending_fragments(self, task_id: str) -> list[str]:
        """The uncovered fragments in a deterministic order (path, position)."""
        coverage = self._registry.coverage(task_id)
        pending = list(coverage.uncovered_fragments)
        # Order: documents by path first, then by fragment position.

        def sort_key(fragment_id: str) -> tuple[str, int]:
            fragment = self._backend.get_fragment(fragment_id)
            if fragment is None:
                return ("", 0)
            return (fragment.path, fragment.position)

        return sorted(pending, key=sort_key)

    @beartype
    def _maybe_cover_document(self, task_id: str, document_id: str) -> None:
        """Mark a document covered once all its fragments are covered."""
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
        """Build a `ScanResult` from the registry."""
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
        """Whether the document path falls inside the scope (folder/prefix)."""
        if scope is None or scope in ("", "*", "."):
            return True
        return path == scope or path.startswith(scope.rstrip("/") + "/")


__all__ = ["ExhaustiveScanner", "ScanResult"]
