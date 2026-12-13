"""The Lab 03 main agent and blocking delegation to subagents.

Three roles over one Lab 02 harness (`build_harness`):

- **main** (`build_main_agent`) — the six search tools + `delegate_deep`/`delegate_exhaustive`;
- **deep** (`build_deep_agent`) — the six searches + navigation, its own context, decomposition;
- **exhaustive** (`build_exhaustive_agent`) — the tool set without top-k + `exhaustive_scan`
  over the durable coverage registry.

Delegation happens through **tools**, not fixed scenario fields: the main agent passes a
natural-language task, the subagent runs as a **blocking** call in its own context
(`thread_id`), and returns a structured result
`{status, conclusions, evidence_refs, open_questions, usage}` (+ `covered`/`uncovered`
for exhaustive). The subagent's spend is charged to the parent's shared ledger.

Design choice: delegation is **blocking** (main waits for the subagent); a non-blocking
scheme is **not applicable** (see the README). The harness bounds depth, time, and spend.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from beartype import beartype
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.tools import BaseTool, tool
from langgraph.checkpoint.base import BaseCheckpointSaver

from anlp_core.trace import Tracer
from anlp_harness.budgets import BudgetKind, BudgetLedger
from anlp_harness.cancel import CancellationToken, token_from_deadline
from anlp_harness.config import (
    HarnessSettings,
    harness_settings,
)
from anlp_harness.harness import Harness, build_harness, default_limits
from anlp_harness.state import StateStore

from anlp_nav.config import NavSettings
from anlp_nav.exhaustive import ExhaustiveScanner, ScanResult
from anlp_nav.prompt import deep_prompt, exhaustive_prompt, main_prompt
from anlp_nav.registry import CoverageRegistry, RunStatus
from anlp_nav.search_tools import (
    SearchBackend,
    build_exhaustive_tools,
    build_search_tools,
)

# The durable coverage registry file name in the lab runtime directory.
COVERAGE_DB = "coverage.sqlite"

# Extraction of source references from tool results (for evidence_refs).
_REF_RE = re.compile(r'"(document_id|fragment_id)":\s*"([^"]+)"')


@dataclass
class NavStack:
    """The shared dependencies of the Lab 03 agents (model, search, budget, trace).

    The stack is reused by nested agents so that a subagent's spend lands in the
    parent's budget (one `ledger`) and the trace stays shared.
    """

    nav: NavSettings
    backend: SearchBackend
    chat_model: BaseChatModel | None = None
    checkpointer: BaseCheckpointSaver[Any] | None = None
    tracer: Tracer | None = None
    harness_settings: HarnessSettings | None = None
    ledger: BudgetLedger | None = None
    token: CancellationToken | None = None
    state: StateStore | None = None
    task_id: str = "main"
    # An explicit runtime directory (tests); otherwise `nav.base.runtime_dir` is used,
    # which points to `<repo>/runtime/<lab name>` and survives a run — for tests that
    # would carry coverage/budget across runs.
    runtime_override: Path | None = None

    @property
    def runtime_dir(self) -> Path:
        """The lab runtime directory (coverage registry, state, budgets)."""
        return self.runtime_override if self.runtime_override is not None else self.nav.base.runtime_dir


@dataclass
class NestedRun:
    """The result of a blocking nested-agent run."""

    content: str
    paused: bool
    evidence_refs: list[dict[str, str]] = field(default_factory=list[dict[str, str]])


@beartype
def _json(payload: dict[str, object]) -> str:
    """A JSON tool response (Cyrillic is not escaped)."""
    return json.dumps(payload, ensure_ascii=False)


def _hs(stack: NavStack) -> HarnessSettings:
    """Harness settings: explicit (tests) or from the environment."""
    return stack.harness_settings if stack.harness_settings is not None else harness_settings()


def _ensure_ledger(stack: NavStack, hs: HarnessSettings) -> BudgetLedger:
    """The task's shared ledger: created once and reused by subagents."""
    if stack.ledger is None:
        stack.ledger = BudgetLedger(
            stack.runtime_dir / "budgets.sqlite", _default_limits(hs), task_id=stack.task_id
        )
    return stack.ledger


def _default_limits(hs: HarnessSettings) -> dict[BudgetKind, int]:
    """Budget limits from the harness settings (the same kinds as in Lab 02)."""
    return default_limits(hs)


def _ensure_token(stack: NavStack, hs: HarnessSettings) -> CancellationToken:
    """The task's shared cancellation/deadline token."""
    if stack.token is None:
        stack.token = token_from_deadline(hs.task_deadline_seconds)
    return stack.token


def _ensure_state(stack: NavStack) -> StateStore:
    """The task's shared state (SQLite) for the parent and subagents."""
    if stack.state is None:
        stack.state = StateStore(stack.runtime_dir / "task_state.sqlite")
    return stack.state


async def _build(
    stack: NavStack,
    *,
    extra_tools: list[BaseTool],
    system_prompt: str,
    task_id: str,
) -> Harness:
    """Build an agent harness with a shared budget/token/state and its own prompt."""
    hs = _hs(stack)
    ledger = _ensure_ledger(stack, hs)
    token = _ensure_token(stack, hs)
    state = _ensure_state(stack)
    return await build_harness(
        settings=stack.nav.base,
        harness=hs,
        chat_model=stack.chat_model,
        checkpointer=stack.checkpointer,
        tracer=stack.tracer,
        include_mcp=False,
        token=token,
        ledger=ledger,
        task_id=task_id,
        extra_tools=extra_tools,
        state=state,
        system_prompt=system_prompt,
    )


@beartype
def _extract_evidence(messages: list[BaseMessage]) -> list[dict[str, str]]:
    """Collect unique L2 references (document_id/fragment_id) from the results."""
    seen: set[tuple[str, str]] = set()
    refs: list[dict[str, str]] = []
    for message in messages:
        content = message.content
        text = content if isinstance(content, str) else str(content)
        for kind, value in _REF_RE.findall(text):
            key = (kind, value)
            if key in seen:
                continue
            seen.add(key)
            refs.append({kind: value})
    return refs


@beartype
def _last_answer(messages: list[BaseMessage]) -> str:
    """The last substantive assistant message (the subagent's conclusion)."""
    for message in reversed(messages):
        if isinstance(message, AIMessage) and not message.tool_calls:
            content = message.content
            text = content if isinstance(content, str) else str(content)
            if text.strip():
                return text
    return ""


@beartype
def _paused(messages: list[BaseMessage]) -> bool:
    """Whether the run stopped on budget/cancellation (the `[PAUSED]` marker)."""
    return any(
        isinstance(message, AIMessage) and "[PAUSED]" in str(message.content)
        for message in messages
    )


@beartype
def _usage(ledger: BudgetLedger) -> dict[str, int]:
    """The task's spend by key kinds (for the delegate report)."""
    snapshot = ledger.snapshot()
    return {
        "llm_input_tokens": snapshot["llm_input_tokens"]["spent"],
        "llm_output_tokens": snapshot["llm_output_tokens"]["spent"],
        "steps": snapshot["steps"]["spent"],
        "tool_calls": snapshot["tool_calls"]["spent"],
    }


@beartype
async def _run_nested(harness: Harness, task: str, *, thread_id: str) -> NestedRun:
    """Run a nested agent blocking, in a separate context (`thread_id`)."""
    result = await harness.run_turn(task, thread_id=thread_id)
    raw_messages: Any = result.get("messages", [])
    messages: list[BaseMessage] = (
        cast("list[BaseMessage]", raw_messages) if isinstance(raw_messages, list) else []
    )
    return NestedRun(
        content=_last_answer(messages),
        paused=_paused(messages),
        evidence_refs=_extract_evidence(messages),
    )


def _delegation_payload(
    *,
    status: str,
    conclusions: str,
    evidence_refs: list[dict[str, str]],
    open_questions: list[str],
    usage: dict[str, int],
    covered: list[str] | None = None,
    uncovered: list[str] | None = None,
    coverage: dict[str, object] | None = None,
) -> dict[str, object]:
    """The delegate's unified structured response."""
    payload: dict[str, object] = {
        "ok": True,
        "status": status,
        "conclusions": conclusions,
        "evidence_refs": evidence_refs,
        "open_questions": open_questions,
        "usage": usage,
    }
    if covered is not None:
        payload["covered"] = covered
    if uncovered is not None:
        payload["uncovered"] = uncovered
    if coverage is not None:
        payload["coverage"] = coverage
    return payload


# --- agent assembly ---


@beartype
async def build_deep_agent(
    stack: NavStack,
    *,
    task_id: str = "deep",
) -> Harness:
    """Build the deep subagent: the six searches + navigation, its own prompt/context."""
    tools = build_search_tools(stack.backend, stack.nav)
    return await _build(
        stack, extra_tools=tools, system_prompt=deep_prompt(), task_id=task_id
    )


@beartype
def exhaustive_scan_tool(
    scanner: ExhaustiveScanner, registry: CoverageRegistry, task_id: str
) -> BaseTool:
    """A full-scan tool over a scope without top-k, backed by the durable registry."""

    @tool
    def exhaustive_scan(
        query: str = "", scope: str = "", max_fragments: int = 0, resume: bool = False
    ) -> str:
        """Full scan of a scope: walk every document and every L2 part (no top-k).

        `query` — the substring used to select facts (empty collects every fragment).
        `max_fragments` — the per-pass limit (0 means no limit); with a remainder the
        status is partial. `resume=True` continues from the uncovered fragments without
        resetting coverage.
        """
        if resume:
            if registry.status(task_id) is None:
                return _json({"ok": False, "error": "No task to resume"})
            result: ScanResult = scanner.resume(task_id, query, max_fragments=max_fragments)
        else:
            if registry.status(task_id) is None:
                scanner.init_scope(task_id, scope=scope or None)
            result = scanner.scan(
                task_id, query, scope=scope or None, max_fragments=max_fragments
            )
        return _json({"ok": True, **result.to_dict()})

    return exhaustive_scan


@beartype
async def build_exhaustive_agent(
    stack: NavStack,
    *,
    task_id: str = "exhaustive",
    registry_path: Path | None = None,
) -> Harness:
    """Build the exhaustive subagent: the tool set without top-k + `exhaustive_scan`."""
    path = registry_path if registry_path is not None else stack.runtime_dir / COVERAGE_DB
    registry = CoverageRegistry(path)
    scanner = ExhaustiveScanner(stack.backend, registry)
    tools = build_exhaustive_tools(stack.backend, stack.nav)
    tools.append(exhaustive_scan_tool(scanner, registry, task_id))
    return await _build(
        stack, extra_tools=tools, system_prompt=exhaustive_prompt(), task_id=task_id
    )


@beartype
def build_delegation_tools(stack: NavStack, *, parent_task_id: str) -> list[BaseTool]:
    """The main agent's delegation tools: `delegate_deep`/`delegate_exhaustive`.

    They take a natural-language task and metadata (scope, corpus_id, parent_task_id,
    budget), run the nested agent blocking, and return a structured result.
    """
    hs = _hs(stack)
    ledger = _ensure_ledger(stack, hs)
    owner_task_id = parent_task_id

    @tool
    async def delegate_deep(
        task: str,
        scope: str = "",
        corpus_id: str = "",
        parent_task_id: str = "",
        budget: int = 0,
    ) -> str:
        """Delegate a complex question to the deep subagent (decomposition, several rounds).

        `task` — the natural-language assignment; `scope`/`corpus_id` narrow the area.
        Returns {status, conclusions, evidence_refs, open_questions, usage}.
        """
        owner = parent_task_id or owner_task_id
        deep = await build_deep_agent(stack, task_id=f"{owner}:deep")
        thread_id = f"{owner}:deep:{uuid4().hex[:8]}"
        run = await _run_nested(deep, task, thread_id=thread_id)
        return _json(
            _delegation_payload(
                status="partial" if run.paused else "completed",
                conclusions=run.content,
                evidence_refs=run.evidence_refs,
                open_questions=[] if not run.paused else ["budget exhausted before completion"],
                usage=_usage(ledger),
            )
        )

    @tool
    async def delegate_exhaustive(
        task: str,
        scope: str = "",
        query: str = "",
        max_fragments: int = 0,
        resume: bool = False,
    ) -> str:
        """Delegate a full scan to the exhaustive subagent (every document and L2 part).

        Returns {status, conclusions, evidence_refs, open_questions, usage,
        covered, uncovered, coverage}. `resume=True` continues an interrupted scan.
        """
        path = stack.runtime_dir / COVERAGE_DB
        registry = CoverageRegistry(path)
        scanner = ExhaustiveScanner(stack.backend, registry)
        scan_task = f"{owner_task_id}:exhaustive"
        tools = build_exhaustive_tools(stack.backend, stack.nav)
        tools.append(exhaustive_scan_tool(scanner, registry, scan_task))
        sub = await _build(
            stack,
            extra_tools=tools,
            system_prompt=exhaustive_prompt(),
            task_id=scan_task,
        )
        thread_id = f"{owner_task_id}:exhaustive:{uuid4().hex[:8]}"
        run = await _run_nested(sub, task, thread_id=thread_id)
        coverage = scanner.coverage(scan_task)
        run_status: RunStatus | None = registry.status(scan_task)
        status: str = "partial" if run.paused else (run_status or "partial")
        return _json(
            _delegation_payload(
                status=status,
                conclusions=run.content,
                evidence_refs=run.evidence_refs,
                open_questions=[] if status == "completed" else ["scope is not fully covered"],
                usage=_usage(ledger),
                covered=coverage.covered_documents,
                uncovered=coverage.uncovered_documents,
                coverage=coverage.to_dict(),
            )
        )

    return [delegate_deep, delegate_exhaustive]


@beartype
async def build_main_agent(stack: NavStack) -> Harness:
    """Build the main agent: the six search tools + deep/exhaustive delegation."""
    tools = build_search_tools(stack.backend, stack.nav)
    tools.extend(build_delegation_tools(stack, parent_task_id=stack.task_id))
    return await _build(
        stack, extra_tools=tools, system_prompt=main_prompt(), task_id=stack.task_id
    )


__all__ = [
    "COVERAGE_DB",
    "NavStack",
    "NestedRun",
    "build_deep_agent",
    "build_delegation_tools",
    "build_exhaustive_agent",
    "build_main_agent",
    "exhaustive_scan_tool",
]
