"""The Lab 03 CLI: navigational search, ingestion, coverage, and task control.

Commands:

- `bootstrap-es` — create the L0/L1/L2 indexes;
- `ingest --folder <folder>` — build L0/L1/L2 and write them to ES;
- `nav <document_id>` — the L1 structure and L2 sections;
- `search <level> <mode> <query>` — one of the six search combinations;
- `ask "text"` / `chat` — the main agent with deep/exhaustive delegation;
- `coverage` — exhaustive scan coverage (covered/uncovered) from the durable registry;
- `state` / `history` / `graph` — state, history, and graph from the harness (Lab 02);
- `pause` / `resume` / `cancel` / `limits` — task control from the harness (Lab 02).

Every CLI call is a new process; the graph/task/budget/coverage state lives in SQLite
(`runtime/lab03-navigation/`) and survives a restart. `settings` is passed explicitly
(Lab 03 path isolation).
"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from beartype import beartype

from anlp_core.trace import Tracer
from anlp_harness.budgets import BudgetKind
from anlp_harness.checkpoints import open_checkpointer
from anlp_harness.harness import Harness
from anlp_nav.agents import COVERAGE_DB, NavStack, build_main_agent
from anlp_nav.bootstrap_es import bootstrap_indexes
from anlp_nav.config import NavSettings, nav_settings
from anlp_nav.es_backend import elastic_backend
from anlp_nav.ingest import ingest_folder
from anlp_nav.registry import CoverageRegistry

EXIT_WORDS = {"/quit", "/exit", "exit", "quit"}

# Commands that work with state/budget without a model turn.
STATE_COMMANDS = {
    "status", "pause", "resume", "cancel", "limits", "state", "history", "graph",
}

# Commands that require the main agent (ES backend + harness).
AGENT_COMMANDS = {"ask", "chat"}


def _dump(value: Any) -> str:
    """Serialize a value to readable JSON."""
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


# --- synchronous commands (no LLM) ---


@beartype
def _cmd_bootstrap() -> int:
    """Create the L0/L1/L2 indexes (idempotently)."""
    indexes = bootstrap_indexes()
    print(f"Indexes created: {indexes}")
    return 0


@beartype
def _cmd_ingest(folder: str, *, with_embeddings: bool = True) -> int:
    """Build the corpus levels deterministically and write them to ES.

    A relative `folder` is resolved from the lab root (as in the README:
    `anlp-nav ingest --folder workspace/data`). The agentic mode (the LLM organizes the
    folder) is `--agentic` and `_async_main`.
    """
    cfg = nav_settings()
    target = Path(folder)
    if not target.is_absolute():
        target = cfg.base.lab_root / folder
    result = ingest_folder(target, cfg, with_embeddings=with_embeddings)
    print(f"Ingestion: {result.documents} documents, {result.fragments} L2 fragments")
    return 0


@beartype
def _cmd_nav(document_id: str) -> int:
    """Show a document's L1 structure and L2 sections."""
    backend = elastic_backend()
    summary = backend.get_l1(document_id)
    if summary is None:
        print(f"L1 not found: {document_id}")
        return 1
    print(f"{summary.title} ({summary.document_id})")
    print(summary.summary)
    for section in summary.structure:
        print(f"  [{section.start_line}-{section.end_line}] {section.title} ({section.section_id})")
    return 0


@beartype
def _cmd_search(level: str, mode: str, query: str) -> int:
    """Run one of the six search combinations and print the results."""
    backend = elastic_backend()
    if mode == "full-text":
        page = backend.full_text(level, query, scope=None, page=1, page_size=5, complete=False, cursor=None)  # type: ignore[arg-type]
    elif mode == "grep":
        page = backend.grep(level, query, scope=None, page=1, page_size=5, complete=False, cursor=None)  # type: ignore[arg-type]
    elif mode == "vector":
        page = backend.vector(level, query, scope=None, page=1, page_size=5, complete=False, cursor=None)  # type: ignore[arg-type]
    else:
        print("mode must be full-text | grep | vector")
        return 1
    print(f"{mode} {level}: total={page.total}")
    for hit in page.hits:
        print(f"  {hit.hit_id} ({hit.path}:{hit.start_line}-{hit.end_line}) {hit.snippet[:80]}")
    return 0


@beartype
def coverage_report(path: Path, task_id: str) -> int:
    """Print the scan coverage from the registry at the given path. Return an exit code."""
    if not path.exists():
        print(f"Coverage registry not found: {path}")
        return 1
    registry = CoverageRegistry(path)
    scan_task = task_id if task_id.endswith(":exhaustive") else f"{task_id}:exhaustive"
    status = registry.status(scan_task)
    if status is None:
        print(f"Scan task not found: {scan_task}")
        registry.close()
        return 1
    coverage = registry.coverage(scan_task)
    print(f"Status: {status}")
    print(_dump(coverage.to_dict()))
    registry.close()
    return 0


@beartype
def _cmd_coverage(task_id: str, settings: NavSettings | None = None) -> int:
    """Show exhaustive scan coverage (covered/uncovered) from the durable registry."""
    cfg = settings if settings is not None else nav_settings()
    return coverage_report(cfg.base.runtime_dir / COVERAGE_DB, task_id)


# --- agent assembly and turn execution ---


@beartype
def _nav_stack(
    cfg: NavSettings, *, tracer: Tracer | None, task_id: str, checkpointer: Any
) -> NavStack:
    """Build a `NavStack` for the CLI: ES backend, trace, shared budget/state."""
    return NavStack(
        nav=cfg,
        backend=elastic_backend(cfg),
        checkpointer=checkpointer,
        tracer=tracer,
        task_id=task_id,
    )


@beartype
async def _run_turn(harness: Harness, text: str, thread_id: str) -> None:
    """Run one turn and print the final answer."""
    result = await harness.run_turn(text, thread_id=thread_id)
    messages = cast(list[Any], result.get("messages", []))
    for message in reversed(messages):
        content = getattr(message, "content", "")
        if content and getattr(message, "type", "") == "ai":
            print(f"agent> {content}")
            break


def _limits_payload(args: argparse.Namespace) -> dict[BudgetKind, int]:
    """Build the new-limit dict from the CLI arguments (only those set)."""
    payload: dict[BudgetKind, int] = {}
    names: tuple[BudgetKind, ...] = (
        "llm_input_tokens", "llm_output_tokens", "steps", "tool_calls",
        "web_searches", "web_fetches", "compactions",
    )
    for name in names:
        value = getattr(args, name)
        if isinstance(value, int):
            payload[name] = value
    return payload


def _handle_state_command(args: argparse.Namespace, harness: Harness) -> bool:
    """Handle a state/budget command. `True` if the command was handled."""
    if args.cmd == "graph":
        print(harness.agent.get_graph().draw_mermaid())
        return True
    if args.cmd == "status":
        print(_dump(harness.status()))
        return True
    if args.cmd == "state":
        if harness.state is None:
            print(_dump({}))
            return True
        task = harness.state.state(args.task_id)
        print(_dump(task.__dict__ if task is not None else {}))
        return True
    if args.cmd == "history":
        print(_dump(harness.history(args.task_id)))
        return True
    if args.cmd == "pause":
        print(_dump({"paused": harness.pause(), "status": harness.status()["task"]}))
        return True
    if args.cmd == "resume":
        print(_dump({"resumed": harness.resume(), "status": harness.status()["task"]}))
        return True
    if args.cmd == "cancel":
        print(_dump({"cancelled": harness.cancel(), "status": harness.status()["task"]}))
        return True
    if args.cmd == "limits":
        payload = _limits_payload(args)
        if not payload:
            print(_dump(harness.status()))
            return True
        snapshot = harness.ledger.raise_limits(payload)
        print(_dump({"updated": payload, "budget": snapshot}))
        return True
    return False


@beartype
async def _agentic_ingest(folder: str, *, tracer_label: str) -> int:
    """Agentic ingestion: the LLM organizes the folder, then the levels are written deterministically."""
    from anlp_nav.ingest import run_ingestion

    cfg = nav_settings()
    cfg.base.runtime_dir.mkdir(parents=True, exist_ok=True)
    target = Path(folder)
    if not target.is_absolute():
        target = cfg.base.lab_root / folder
    # `run_ingestion` takes a path relative to the workspace root (the safe_path guarantee).
    relative = target.resolve().relative_to(cfg.base.workspace_root.resolve()).as_posix()
    tracer = Tracer(cfg.base.traces_dir, label=tracer_label)
    result = await run_ingestion(Path(relative), cfg.base, tracer=tracer, thread_id="ingest")
    print(f"Agentic ingestion: {result.documents} documents, {result.fragments} L2 fragments")
    return 0


@beartype
async def _async_main(args: argparse.Namespace) -> int:
    """The main asynchronous CLI logic (agent, state, coverage)."""
    cfg = nav_settings()
    cfg.base.runtime_dir.mkdir(parents=True, exist_ok=True)

    if args.cmd == "coverage":
        return _cmd_coverage(str(args.task_id))

    if args.cmd == "ingest" and args.agentic:
        return await _agentic_ingest(str(args.folder), tracer_label=str(args.label))

    tracer: Tracer | None = None
    if not args.no_trace:
        tracer = Tracer(cfg.base.traces_dir, label=str(args.label))

    async with open_checkpointer(cfg.base.runtime_dir) as saver:
        stack = _nav_stack(cfg, tracer=tracer, task_id=str(args.task_id), checkpointer=saver)
        harness = await build_main_agent(stack)

        if args.cmd in STATE_COMMANDS and _handle_state_command(args, harness):
            return 0

        if args.cmd == "ask":
            await _run_turn(harness, str(args.text), str(args.thread))
            return 0

        if args.cmd == "chat":
            while True:
                try:
                    text = input("you> ")
                except (EOFError, KeyboardInterrupt):
                    break
                if text.strip().lower() in EXIT_WORDS:
                    break
                if not text.strip():
                    continue
                await _run_turn(harness, text, str(args.thread))
            return 0
    return 0


@beartype
def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(prog="anlp-nav", description="Lab 03 — navigational search")
    parser.add_argument("--thread", default="nav", help="Conversation ID (history is keyed by it)")
    parser.add_argument("--task-id", default="nav", help="Task ID (budget/state/coverage)")
    parser.add_argument("--label", default="nav", help="Trace file label")
    parser.add_argument("--no-trace", action="store_true", help="Do not write a JSONL trace")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("bootstrap-es", help="Create the L0/L1/L2 indexes (idempotently)")

    ingest = sub.add_parser("ingest", help="Build L0/L1/L2 and write them to ES")
    ingest.add_argument("--folder", required=True, help="Corpus folder (e.g. workspace/data)")
    ingest.add_argument(
        "--no-embeddings", action="store_true",
        help="Skip embeddings (a deterministic, network-free run)",
    )
    ingest.add_argument(
        "--agentic", action="store_true",
        help="Agentic mode: the LLM organizes the folder, then the levels are written (needs a key)",
    )

    nav = sub.add_parser("nav", help="A document's L1 structure and L2 sections")
    nav.add_argument("document_id", help="document_id from L0")

    search = sub.add_parser("search", help="One of the six search combinations")
    search.add_argument("level", choices=["l1", "l2"])
    search.add_argument("mode", choices=["full-text", "grep", "vector"])
    search.add_argument("query")

    sub.add_parser("ask", help="A single request to the main agent").add_argument("text")
    sub.add_parser("chat", help="An interactive dialog (deep/exhaustive delegation)")
    sub.add_parser("coverage", help="Exhaustive scan coverage (covered/uncovered)")
    sub.add_parser("status", help="Task budget and status")
    sub.add_parser("state", help="The saved task state")
    sub.add_parser("history", help="History: requests, queue, ranges, facts")
    sub.add_parser("pause", help="Pause the task")
    sub.add_parser("resume", help="Resume the task from saved progress")
    sub.add_parser("cancel", help="Cancel the task (keeping progress)")
    sub.add_parser("graph", help="The graph diagram (mermaid)")

    limits = sub.add_parser("limits", help="Raise budget limits (spend is preserved)")
    for kind in (
        "llm_input_tokens", "llm_output_tokens", "steps", "tool_calls",
        "web_searches", "web_fetches", "compactions",
    ):
        limits.add_argument(f"--{kind.replace('_', '-')}", type=int, default=None)
    return parser


@beartype
def main(argv: Sequence[str] | None = None) -> int:
    """The CLI entry point. Return an exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd == "bootstrap-es":
        return _cmd_bootstrap()
    if args.cmd == "ingest" and not args.agentic:
        return _cmd_ingest(str(args.folder), with_embeddings=not bool(args.no_embeddings))
    if args.cmd == "nav":
        return _cmd_nav(str(args.document_id))
    if args.cmd == "search":
        return _cmd_search(str(args.level), str(args.mode), str(args.query))
    if args.cmd is None:
        parser.print_help()
        return 0
    try:
        return asyncio.run(_async_main(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
