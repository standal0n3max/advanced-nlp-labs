"""Assemble the Lab 02 harness on top of `build_organizer_agent` (Lab 01).

Key subtlety: `build_organizer_agent` takes `settings` from its argument, otherwise
`get_settings()` (= Lab 01). The harness **must** pass
`settings=settings_for_lab("lab02-harness")` explicitly, or `skills_dir`/`traces_dir`/
`runtime_dir` would point into Lab 01.

Middleware order (contract):
`BudgetMiddleware` -> `CompactionMiddleware` -> `OutputGuard` -> the default
limits/tracing (`anlp_core.agent.default_middleware`). We do not use an explicit
`pre_model_hook`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from beartype import beartype
from langchain.agents.middleware import AgentMiddleware, AgentState, ToolCallRequest, hook_config
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool, tool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.runtime import Runtime
from langgraph.types import Command

from anlp_agent.agent import build_organizer_agent
from anlp_agent.prompt import build_system_prompt
from anlp_core.config import Settings, settings_for_lab
from anlp_core.skills import skills_metadata
from anlp_core.trace import Tracer

from anlp_harness.artifacts import ArtifactStore
from anlp_harness.budgets import BUDGET_KINDS, BudgetKind, BudgetLedger
from anlp_harness.cancel import CancellationToken, token_from_deadline
from anlp_harness.compaction import CompactionMiddleware
from anlp_harness.config import (
    HARNESS_LAB,
    HarnessSettings,
    budgets_db_path,
    harness_settings,
    resolve_artifacts_dir,
)
from anlp_harness.context import estimate_request_tokens
from anlp_harness.limits import OutputGuard
from anlp_harness.ranges import build_range_tools
from anlp_harness.state import StateStore
from anlp_harness.tokens import count_text_tokens, count_tool_schema_tokens, usage_from_message
from anlp_harness.web import WebStack, build_web_tools

@beartype
def default_limits(harness: HarnessSettings) -> dict[BudgetKind, int]:
    """Budget limits from the harness settings."""
    return {
        "llm_input_tokens": harness.budget_llm_input_tokens,
        "llm_output_tokens": harness.budget_llm_output_tokens,
        "steps": harness.budget_steps,
        "tool_calls": harness.budget_tool_calls,
        "web_searches": harness.budget_web_searches,
        "web_fetches": harness.budget_web_fetches,
        "compactions": harness.budget_compactions,
    }


@beartype
def tools_from_agent(agent: Any) -> list[BaseTool]:
    """Extract the tools actually bound to the graph (for schema estimation).

    Returns an empty list if the internal structure is unavailable: the context
    estimate is then slightly low, but the assembly does not fail.
    """
    try:
        node = agent.nodes["tools"]
        bound = node.bound
        tools_by_name: dict[str, BaseTool] = dict(bound.tools_by_name)
        return list(tools_by_name.values())
    except (AttributeError, KeyError, TypeError):
        return []


class BudgetMiddleware(AgentMiddleware):
    """Budget middleware: reserve before a call, reconcile after.

    - `before_model`: reserve input tokens + a step; stop with the partial result
      preserved on exhaustion;
    - `after_model`: reconcile from `usage_metadata` + reserve tool-calls for the
      upcoming tool run;
    - `awrap_tool_call`: a safety net — do not start a tool call that does not fit.
    """

    def __init__(
        self,
        ledger: BudgetLedger,
        token: CancellationToken,
        guard: OutputGuard,
        *,
        static_context_tokens: int,
        output_reservation: int,
        margin_ratio: float,
        tracer: Tracer | None = None,
    ) -> None:
        self.ledger = ledger
        self.token = token
        self.guard = guard
        self.static_context_tokens = static_context_tokens
        self.output_reservation = output_reservation
        self.margin_ratio = margin_ratio
        self.tracer = tracer

    def _estimate(self, messages: Sequence[Any]) -> int:
        """Estimate the current request input (messages + fixed overhead)."""
        return estimate_request_tokens(
            messages=messages,
            system_prompt="",
            skills_text="",
            tools=(),
            output_reservation=self.output_reservation,
            margin_ratio=self.margin_ratio,
        ) + self.static_context_tokens

    def _pause(self, reason: str) -> dict[str, Any]:
        """Stop the task with a reason (the partial result is kept by the checkpointer)."""
        if self.tracer is not None:
            self.tracer.event("budget_stop", reason=reason, snapshot=self.ledger.snapshot())
        return {
            "messages": [AIMessage(content=f"[PAUSED] budget: {reason}")],
            "jump_to": "end",
        }

    @hook_config(can_jump_to=["end"])
    def before_model(self, state: AgentState[Any], runtime: Runtime[Any]) -> dict[str, Any] | None:
        """Reserve input tokens and a step; stop on exhaustion."""
        if self.token.is_cancelled():
            return self._pause(f"cancelled: {self.token.cancel_reason()}")
        messages = list(state["messages"])
        estimate = self._estimate(messages)
        if not self.ledger.reserve("llm_input_tokens", estimate):
            return self._pause("llm_input_tokens_exhausted")
        if not self.ledger.reserve("llm_output_tokens", self.output_reservation):
            return self._pause("llm_output_tokens_exhausted")
        if not self.ledger.charge("steps"):
            return self._pause("steps_exhausted")
        self.guard.reset_step()
        if self.tracer is not None:
            self.tracer.event(
                "context_estimate",
                estimated_input_tokens=estimate,
                snapshot=self.ledger.snapshot(),
            )
        return None

    @hook_config(can_jump_to=["end"])
    def after_model(self, state: AgentState[Any], runtime: Runtime[Any]) -> dict[str, Any] | None:
        """Reconcile usage; reserve tool-calls before they run."""
        messages = list(state["messages"])
        if messages:
            usage = usage_from_message(messages[-1])
            if usage is not None:
                self.ledger.reconcile("llm_input_tokens", usage[0])
                self.ledger.reconcile("llm_output_tokens", usage[1])
                if self.tracer is not None:
                    self.tracer.event(
                        "usage_reconciled", input_tokens=usage[0], output_tokens=usage[1]
                    )
        pending = self._pending_tool_calls(messages)
        if pending and not self.ledger.reserve("tool_calls", pending):
            return self._pause("tool_calls_exhausted")
        return None

    @staticmethod
    def _pending_tool_calls(messages: Sequence[Any]) -> int:
        """How many tool calls the last AI message will execute."""
        if not messages:
            return 0
        last = messages[-1]
        if isinstance(last, AIMessage) and last.tool_calls:
            return len(last.tool_calls)
        return 0

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """Safety net: do not run a tool call when the budget is exhausted or cancelled."""
        if self.token.is_cancelled():
            return ToolMessage(
                content=f"[PAUSED] cancelled: {self.token.cancel_reason()}",
                tool_call_id=str(request.tool_call.get("id", "")),
            )
        return await handler(request)


@dataclass
class Harness:
    """An assembled harness: agent + budget + artifacts + guard + compaction."""

    agent: Any
    settings: Settings
    harness: HarnessSettings
    ledger: BudgetLedger
    artifacts: ArtifactStore
    guard: OutputGuard
    compaction: CompactionMiddleware
    token: CancellationToken
    root: Path
    state: StateStore | None = None
    web: WebStack | None = None
    task_id: str = "default"
    tracer: Tracer | None = None
    extra_tools: list[BaseTool] = field(default_factory=list[BaseTool])

    @beartype
    def run_config(self, thread_id: str) -> dict[str, Any]:
        """The graph run config (thread_id + recursion limit).

        LangGraph counts supersteps (model + tools). Each model step is followed by
        at most one tool node, so we take the limit with headroom: otherwise a long
        autonomous run fails on recursion_limit before the budget does.
        """
        return {
            "configurable": {"thread_id": thread_id},
            "recursion_limit": max(50, self.harness.budget_steps * 3 + 20),
        }

    @beartype
    async def run_turn(self, text: str, *, thread_id: str) -> dict[str, Any]:
        """Run one user turn and return the final state."""
        if self.tracer is not None:
            self.tracer.message("user", text)
        if self.state is not None:
            self.state.init_task(self.task_id, goal=text)
            self.state.update_fields(self.task_id, goal=text)
            self.state.set_status(self.task_id, "running")
        config = self.run_config(thread_id)
        result = await self.agent.ainvoke({"messages": [HumanMessage(text)]}, config)
        return dict(result)

    @beartype
    def pause(self, reason: str = "paused by user") -> bool:
        """Pause the task (unfinished work is not marked completed)."""
        if self.state is None:
            return False
        return self.state.set_status(self.task_id, "paused")

    @beartype
    def resume(self) -> bool:
        """Resume the task from saved progress (without resetting spend)."""
        if self.state is None:
            return False
        return self.state.set_status(self.task_id, "running")

    @beartype
    def cancel(self, reason: str = "cancelled by user") -> bool:
        """Cancel the task: stop new steps and save progress/reason."""
        self.token.cancel(reason)
        if self.state is None:
            return False
        self.state.add_error(self.task_id, f"cancelled: {reason}")
        return self.state.set_status(self.task_id, "cancelled")

    @beartype
    def complete(self) -> bool:
        """Mark the task completed (only from an allowed status)."""
        if self.state is None:
            return False
        return self.state.set_status(self.task_id, "completed")

    @beartype
    def fail(self, reason: str) -> bool:
        """Mark the task failed with a reason."""
        if self.state is None:
            return False
        self.state.add_error(self.task_id, reason)
        return self.state.set_status(self.task_id, "failed")

    @beartype
    def status(self) -> dict[str, Any]:
        """A harness state snapshot: budget, cancellation, compactions, task, queue."""
        task = self.state.state(self.task_id) if self.state is not None else None
        queue_counts = (
            self.state.queue_counts(self.task_id) if self.state is not None else {}
        )
        return {
            "task_id": self.task_id,
            "cancelled": self.token.is_cancelled(),
            "cancel_reason": self.token.cancel_reason(),
            "compactions": self.compaction.compactions,
            "task": (
                {
                    "status": task.status,
                    "goal": task.goal,
                    "topic": task.topic,
                    "summary": task.summary,
                    "updated_at": task.updated_at,
                }
                if task is not None
                else None
            ),
            "queue": queue_counts,
            "budget": self.ledger.snapshot(),
        }

    @beartype
    def history(self, task_id: str | None = None) -> dict[str, Any]:
        """Saved task history: queries, queue, ranges, facts, errors."""
        if self.state is None:
            return {}
        target = task_id if task_id is not None else self.task_id
        return {
            "search_queries": self.state.search_queries(target),
            "queue": [record.__dict__ for record in self.state.queue(target)],
            "processed_ranges": self.state.processed_ranges(target),
            "evidence": self.state.evidence(target),
            "errors": self.state.errors(target),
        }


@beartype
def build_read_artifact_tool(store: ArtifactStore) -> BaseTool:
    """The `read_artifact` tool: read more of the full output by id and line range."""

    @tool
    def read_artifact(artifact_id: str, start: int = 0, end: int = 0) -> str:
        """Read lines of the full output from an artifact (start/end 1-based; 0 = edge)."""
        return store.read_range(artifact_id, start, end)

    return read_artifact


@beartype
async def build_harness(
    settings: Settings | None = None,
    harness: HarnessSettings | None = None,
    *,
    chat_model: BaseChatModel | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    tracer: Tracer | None = None,
    include_mcp: bool = True,
    token: CancellationToken | None = None,
    ledger: BudgetLedger | None = None,
    task_id: str = "default",
    extra_tools: list[BaseTool] | None = None,
    state: StateStore | None = None,
    web: WebStack | None = None,
    system_prompt: str | None = None,
) -> Harness:
    """Assemble the harness: the Lab 01 agent + harness middleware.

    We pass `settings=settings_for_lab("lab02-harness")` explicitly so the paths do
    not point into Lab 01. `extra_tools` extend the built-in harness tools (web
    stack, ranges, etc.). `state`/`web` can be passed ready-made (a restart in a new
    process). `system_prompt` is a consuming lab's own instruction (Lab 03).
    """
    cfg = settings if settings is not None else settings_for_lab(HARNESS_LAB)
    hs = harness if harness is not None else harness_settings()
    cfg.runtime_dir.mkdir(parents=True, exist_ok=True)

    ledger = ledger if ledger is not None else BudgetLedger(
        budgets_db_path(cfg), default_limits(hs), task_id=task_id
    )
    token = token if token is not None else token_from_deadline(hs.task_deadline_seconds)
    artifacts = ArtifactStore(resolve_artifacts_dir(cfg, hs))
    guard = OutputGuard(
        artifacts,
        max_result_chars=hs.max_tool_result_chars,
        max_step_chars=hs.max_step_output_chars,
    )
    store = state if state is not None else StateStore(cfg.runtime_dir / "task_state.sqlite")
    store.init_task(task_id)

    # Skills: our own + Lab 01's (so ingestion stays Lab01-compatible).
    skills_dirs = [cfg.skills_dir, settings_for_lab("lab01-agent").skills_dir]
    root = cfg.workspace_root
    root.mkdir(parents=True, exist_ok=True)

    web_stack = web if web is not None else WebStack(
        settings=hs,
        ledger=ledger,
        state=store,
        token=token,
        task_id=task_id,
        cache_dir=cfg.runtime_dir / "web_cache",
        fixture_base_url=hs.fixture_base_url,
    )

    extra_tools_list: list[BaseTool] = [
        build_read_artifact_tool(artifacts),
        *build_range_tools(root),
        *build_web_tools(web_stack),
    ]
    if extra_tools:
        extra_tools_list.extend(extra_tools)

    # Fixed overhead: system prompt + skills metadata + tool schemas.
    base_prompt = build_system_prompt(cfg, skills_metadata=skills_metadata(skills_dirs, cfg))
    system_prompt = system_prompt if system_prompt is not None else base_prompt
    static_context_tokens = count_text_tokens(system_prompt)

    compaction = CompactionMiddleware(
        chat_model if chat_model is not None else _placeholder_model(cfg),
        ledger,
        token,
        working_context_limit=hs.working_context_limit,
        output_reservation=hs.output_reservation,
        margin_ratio=hs.estimation_margin_ratio,
        static_context_tokens=static_context_tokens,
        summary_chunk_tokens=hs.summary_chunk_tokens,
        tracer_event=tracer.event if tracer is not None else None,
    )
    budget = BudgetMiddleware(
        ledger,
        token,
        guard,
        static_context_tokens=static_context_tokens,
        output_reservation=hs.output_reservation,
        margin_ratio=hs.estimation_margin_ratio,
        tracer=tracer,
    )

    agent = await build_organizer_agent(
        settings=cfg,
        checkpointer=checkpointer,
        chat_model=chat_model,
        tracer=tracer,
        extra_tools=extra_tools_list,
        extra_middleware=[budget, compaction, guard],
        skills_dirs=skills_dirs,
        workspace_root=root,
        include_mcp=include_mcp,
        system_prompt=system_prompt,
    )
    # Refine the overhead from the graph's actual tool schemas.
    tools = tools_from_agent(agent)
    static_context_tokens += count_tool_schema_tokens(tools)
    compaction.static_context_tokens = static_context_tokens
    budget.static_context_tokens = static_context_tokens

    return Harness(
        agent=agent,
        settings=cfg,
        harness=hs,
        ledger=ledger,
        artifacts=artifacts,
        guard=guard,
        compaction=compaction,
        token=token,
        root=root,
        state=store,
        web=web_stack,
        task_id=task_id,
        tracer=tracer,
        extra_tools=extra_tools_list,
    )


def _placeholder_model(cfg: Settings) -> BaseChatModel:
    """The model for summarization when `chat_model` is not passed (lazy assembly)."""
    from anlp_core.llm import build_chat_model

    return build_chat_model(cfg)


__all__ = [
    "BUDGET_KINDS",
    "Harness",
    "BudgetMiddleware",
    "build_harness",
    "default_limits",
    "tools_from_agent",
]