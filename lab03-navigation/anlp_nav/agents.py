"""M4 — главный агент Lab 03 и блокирующее делегирование субагентам.

Три роли поверх одного харнесса Lab 02 (`build_harness`):

- **main** (`build_main_agent`) — инструменты M3 + `delegate_deep`/`delegate_exhaustive`;
- **deep** (`build_deep_agent`) — 6 поисков + навигация, свой контекст, декомпозиция;
- **exhaustive** (`build_exhaustive_agent`) — набор без top-k + `exhaustive_scan`
  поверх durable-реестра (M5).

Делегация — через **инструменты**, а не фиксированные поля сценария: главный агент
передаёт естественно-языковую задачу, субагент запускается **блокирующим** вызовом в
своём контексте (`thread_id`) и возвращает структурированный результат
`{status, conclusions, evidence_refs, open_questions, usage}` (+ `covered/uncovered`
для exhaustive). Бюджет субагента списывается в **общий ledger родителя**.

Выбор реализации: делегирование **блокирующее** (main ждёт субагента), nonblocking —
**not applicable** (см. README). Глубину/время/расход ограничивает харнесс.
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

# Имя файла durable-реестра покрытия (M5) в runtime-каталоге лабы.
COVERAGE_DB = "coverage.sqlite"

# Извлечение ссылок на источник из результатов инструментов (для evidence_refs).
_REF_RE = re.compile(r'"(document_id|fragment_id)":\s*"([^"]+)"')


@dataclass
class NavStack:
    """Общие зависимости агентов Lab 03 (модель, поиск, бюджет, трейс).

    Стек переиспользуется вложенными агентами, чтобы расход субагента попадал в
    бюджет родителя (один `ledger`), а трейс оставался общим.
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
    # Явный runtime-каталог (тесты): иначе берётся `nav.base.runtime_dir`, который
    # указывает в `<repo>/runtime/<имя лабы>` и переживает прогон — для тестов это
    # означало бы перенос покрытия/бюджета между запусками.
    runtime_override: Path | None = None

    @property
    def runtime_dir(self) -> Path:
        """Runtime-каталог лабы (реестр покрытия, состояние, бюджеты)."""
        return self.runtime_override if self.runtime_override is not None else self.nav.base.runtime_dir


@dataclass
class NestedRun:
    """Итог блокирующего запуска вложенного агента."""

    content: str
    paused: bool
    evidence_refs: list[dict[str, str]] = field(default_factory=list[dict[str, str]])


@beartype
def _json(payload: dict[str, object]) -> str:
    """JSON-ответ инструмента (кириллица не экранируется)."""
    return json.dumps(payload, ensure_ascii=False)


def _hs(stack: NavStack) -> HarnessSettings:
    """Настройки харнесса: явные (тесты) или из окружения."""
    return stack.harness_settings if stack.harness_settings is not None else harness_settings()


def _ensure_ledger(stack: NavStack, hs: HarnessSettings) -> BudgetLedger:
    """Общий ledger задачи: создаётся один раз и переиспользуется субагентами."""
    if stack.ledger is None:
        stack.ledger = BudgetLedger(
            stack.runtime_dir / "budgets.sqlite", _default_limits(hs), task_id=stack.task_id
        )
    return stack.ledger


def _default_limits(hs: HarnessSettings) -> dict[BudgetKind, int]:
    """Лимиты бюджета по настройкам харнесса (те же виды, что в Lab 02)."""
    return default_limits(hs)


def _ensure_token(stack: NavStack, hs: HarnessSettings) -> CancellationToken:
    """Общий токен отмены/дедлайна задачи."""
    if stack.token is None:
        stack.token = token_from_deadline(hs.task_deadline_seconds)
    return stack.token


def _ensure_state(stack: NavStack) -> StateStore:
    """Общее состояние задачи (SQLite) для родителя и субагентов."""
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
    """Собрать харнесс агента с общим бюджетом/токеном/состоянием и своим промптом."""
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
    """Собрать уникальные ссылки на L2 (document_id/fragment_id) из результатов."""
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
    """Последнее содержательное сообщение ассистента (итог субагента)."""
    for message in reversed(messages):
        if isinstance(message, AIMessage) and not message.tool_calls:
            content = message.content
            text = content if isinstance(content, str) else str(content)
            if text.strip():
                return text
    return ""


@beartype
def _paused(messages: list[BaseMessage]) -> bool:
    """Прерван ли прогон по бюджету/отмене (маркер `[PAUSED]`)."""
    return any(
        isinstance(message, AIMessage) and "[PAUSED]" in str(message.content)
        for message in messages
    )


@beartype
def _usage(ledger: BudgetLedger) -> dict[str, int]:
    """Расход задачи по ключевым видам (для отчёта делегата)."""
    snapshot = ledger.snapshot()
    return {
        "llm_input_tokens": snapshot["llm_input_tokens"]["spent"],
        "llm_output_tokens": snapshot["llm_output_tokens"]["spent"],
        "steps": snapshot["steps"]["spent"],
        "tool_calls": snapshot["tool_calls"]["spent"],
    }


@beartype
async def _run_nested(harness: Harness, task: str, *, thread_id: str) -> NestedRun:
    """Блокирующе выполнить вложенного агента в отдельном контексте (`thread_id`)."""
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
    """Единый структурированный ответ делегата."""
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


# --- сборка агентов ---


@beartype
async def build_deep_agent(
    stack: NavStack,
    *,
    task_id: str = "deep",
) -> Harness:
    """Собрать deep-субагента: 6 поисков + навигация, свой промпт/контекст."""
    tools = build_search_tools(stack.backend, stack.nav)
    return await _build(
        stack, extra_tools=tools, system_prompt=deep_prompt(), task_id=task_id
    )


@beartype
def exhaustive_scan_tool(
    scanner: ExhaustiveScanner, registry: CoverageRegistry, task_id: str
) -> BaseTool:
    """Инструмент полного перебора scope без top-k поверх durable-реестра."""

    @tool
    def exhaustive_scan(
        query: str = "", scope: str = "", max_fragments: int = 0, resume: bool = False
    ) -> str:
        """Полный перебор scope: обойти все документы и все L2-части (без top-k).

        `query` — подстрока для отбора фактов (пусто — собрать все фрагменты).
        `max_fragments` — лимит на проход (0 — без лимита); при остатке статус partial.
        `resume=True` — продолжить с непокрытых фрагментов, не сбрасывая покрытие.
        """
        if resume:
            if registry.status(task_id) is None:
                return _json({"ok": False, "error": "нет задачи для resume"})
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
    """Собрать exhaustive-субагента: набор без top-k + `exhaustive_scan`."""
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
    """Инструменты делегирования главного агента: `delegate_deep`/`delegate_exhaustive`.

    Принимают естественно-языковую задачу и метаданные (scope, corpus_id,
    parent_task_id, бюджет); запускают вложенный агент блокирующе и возвращают
    структурированный результат.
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
        """Делегировать сложный вопрос deep-субагенту (декомпозиция, несколько раундов).

        `task` — естественно-языковое задание. `scope`/`corpus_id` уточняют область.
        Возвращает {status, conclusions, evidence_refs, open_questions, usage}.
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
                open_questions=[] if not run.paused else ["бюджет исчерпан до завершения"],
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
        """Делегировать полный перебор exhaustive-субагенту (все документы и L2-части).

        Возвращает {status, conclusions, evidence_refs, open_questions, usage,
        covered, uncovered, coverage}. `resume=True` продолжает прерванный обход.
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
                open_questions=[] if status == "completed" else ["scope не покрыт полностью"],
                usage=_usage(ledger),
                covered=coverage.covered_documents,
                uncovered=coverage.uncovered_documents,
                coverage=coverage.to_dict(),
            )
        )

    owner_task_id = parent_task_id
    return [delegate_deep, delegate_exhaustive]

@beartype
async def build_main_agent(stack: NavStack) -> Harness:
    """Собрать главного агента: инструменты M3 + делегирование deep/exhaustive."""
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
