"""Lazy skill loading: the shared loader.

The system prompt carries only metadata (name + description). The full `SKILL.md`
text is read on demand by the `load_skill` tool.

The loader accepts a **list** of skill directories (`skills_dirs`), so a lab can
pick up both its own skills and those of a previous lab (for example, Lab 02 adds
`analyze_large_docs`/`web_research` and keeps `organize_files`/`index_excerpts`).
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from beartype import beartype
from langchain_core.tools import BaseTool, tool

from anlp_core.config import Settings, get_settings
from anlp_core.paths import safe_path


@beartype
def skill_directories(
    skills_dirs: Sequence[Path] | None = None,
    settings: Settings | None = None,
) -> dict[str, Path]:
    """Map name -> path to SKILL.md for the available skills.

    When `skills_dirs` is omitted, `settings.skills_dir` (the lab's skills) is used.
    On a name collision, the earlier directory in the list wins.
    """
    cfg = settings if settings is not None else get_settings()
    dirs = list(skills_dirs) if skills_dirs is not None else [cfg.skills_dir]
    result: dict[str, Path] = {}
    for directory in dirs:
        if not directory.is_dir():
            continue
        for child in sorted(directory.iterdir()):
            skill_file = child / "SKILL.md"
            if child.is_dir() and skill_file.is_file() and child.name not in result:
                result[child.name] = skill_file
    return result


@beartype
def _parse_front_matter(text: str) -> tuple[str, str]:
    """Extract name/description from the YAML front matter (simplified)."""
    name = ""
    description = ""
    if text.startswith("---"):
        block = text.split("---", 2)[1] if text.count("---") >= 2 else ""
        for line in block.splitlines():
            if line.startswith("name:"):
                name = line.split(":", 1)[1].strip().strip('"').strip("'")
            elif line.startswith("description:"):
                description = line.split(":", 1)[1].strip().strip('"').strip("'")
    return name, description


@beartype
def skills_metadata(
    skills_dirs: Sequence[Path] | None = None,
    settings: Settings | None = None,
) -> list[tuple[str, str]]:
    """Skill metadata: (name, description) for the system prompt."""
    metadata: list[tuple[str, str]] = []
    for name, path in skill_directories(skills_dirs, settings).items():
        _, description = _parse_front_matter(path.read_text(encoding="utf-8"))
        metadata.append((name, description or "(no description)"))
    return metadata


@beartype
def build_skill_tool(
    skills_dirs: Sequence[Path] | None = None,
    settings: Settings | None = None,
) -> BaseTool:
    """Build the `load_skill` tool with lazy reading of the skill text."""
    cfg = settings if settings is not None else get_settings()
    dirs = list(skills_dirs) if skills_dirs is not None else [cfg.skills_dir]

    @tool
    def load_skill(name: str) -> str:
        """Load the full text of a skill by name (for example, organize_files)."""
        directories = skill_directories(dirs, cfg)
        if name not in directories:
            available = ", ".join(sorted(directories)) or "none"
            return f"ERROR: unknown skill '{name}'. Available: {available}"
        # Skills live in skills/, outside the workspace; read them directly by the
        # known path.
        base = directories[name].parent.parent
        path = safe_path(base, name + "/SKILL.md", must_exist=True)
        return str(path.read_text(encoding="utf-8"))

    return load_skill
