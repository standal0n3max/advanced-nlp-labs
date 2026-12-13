"""Assemble the Lab 01 organizer agent on top of the shared `anlp_core.agent` frame.

This is the lab's public reuse point: Lab 02/03 call `build_organizer_agent` to add
their own tools and middleware rather than rebuilding `create_agent`. We do not
write our own model/tool loop.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from beartype import beartype
from langchain_core.language_models.chat_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver

from anlp_core.agent import build_agent
from anlp_core.config import Settings, get_settings
from anlp_core.skills import build_skill_tool, skills_metadata
from anlp_core.trace import Tracer

from .catalog import build_catalog_tools
from .prompt import build_system_prompt
from .tools import build_tools


@beartype
async def build_organizer_agent(
    *,
    settings: Settings | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    chat_model: BaseChatModel | None = None,
    tracer: Tracer | None = None,
    extra_tools: list[Any] | None = None,
    extra_middleware: Sequence[Any] | None = None,
    skills_dirs: Sequence[Path] | None = None,
    workspace_root: Path | None = None,
    include_mcp: bool = True,
    system_prompt: str | None = None,
) -> Any:
    """Build the Lab 01 ReAct organizer agent.

    - `extra_tools` / `extra_middleware` are the contribution of a consuming lab
      (Lab 02/03).
    - `skills_dirs` is the list of skill directories; defaults to this lab's skills.
    - `workspace_root` is the workspace root (for Lab 02 with its own corpus).
    - `system_prompt` is a consuming lab's own instruction (Lab 03); by default the
      Lab 01 organizer prompt is built.
    """
    cfg = settings if settings is not None else get_settings()
    dirs = list(skills_dirs) if skills_dirs is not None else [cfg.skills_dir]

    tools: list[Any] = build_tools(cfg, root_override=workspace_root)
    tools.append(build_skill_tool(dirs, cfg))
    tools.extend(build_catalog_tools(cfg, root_override=workspace_root))
    if extra_tools:
        tools.extend(extra_tools)

    return await build_agent(
        system_prompt=(
            system_prompt
            if system_prompt is not None
            else build_system_prompt(cfg, skills_metadata=skills_metadata(dirs, cfg))
        ),
        tools=tools,
        settings=cfg,
        chat_model=chat_model,
        checkpointer=checkpointer,
        tracer=tracer,
        middleware=extra_middleware,
        include_mcp=include_mcp,
    )
