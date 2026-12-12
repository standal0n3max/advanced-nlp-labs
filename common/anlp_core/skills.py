"""Ленивая загрузка навыков (skills) — общий лоадер.

В системной инструкции — только метаданные (name + description). Полный текст
`SKILL.md` читается инструментом `load_skill` по требованию.

Лоадер принимает **список** каталогов навыков (`skills_dirs`), поэтому лаба может
подхватить и свои навыки, и навыки предыдущей лабы (например, Lab 02 добавляет
`analyze_large_docs`/`web_research` и сохраняет `organize_files`/`index_excerpts`).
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
    """Карта name -> путь к SKILL.md для доступных навыков.

    Если `skills_dirs` не задан, используется `settings.skills_dir` (навыки лабы).
    При совпадении имён приоритет у более раннего каталога в списке.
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
    """Извлечь name/description из YAML-front-matter (упрощённо)."""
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
    """Метаданные навыков: (name, description) для системной инструкции."""
    metadata: list[tuple[str, str]] = []
    for name, path in skill_directories(skills_dirs, settings).items():
        _, description = _parse_front_matter(path.read_text(encoding="utf-8"))
        metadata.append((name, description or "(описание не задано)"))
    return metadata


@beartype
def build_skill_tool(
    skills_dirs: Sequence[Path] | None = None,
    settings: Settings | None = None,
) -> BaseTool:
    """Собрать инструмент `load_skill` с ленивым чтением текста навыка."""
    cfg = settings if settings is not None else get_settings()
    dirs = list(skills_dirs) if skills_dirs is not None else [cfg.skills_dir]

    @tool
    def load_skill(name: str) -> str:
        """Загрузить полный текст навыка по имени (например, organize_files)."""
        directories = skill_directories(dirs, cfg)
        if name not in directories:
            available = ", ".join(sorted(directories)) or "нет"
            return f"ERROR: неизвестный навык '{name}'. Доступны: {available}"
        # Навыки лежат в skills/, вне workspace; читаем напрямую по известному пути.
        base = directories[name].parent.parent
        path = safe_path(base, name + "/SKILL.md", must_exist=True)
        return str(path.read_text(encoding="utf-8"))

    return load_skill
