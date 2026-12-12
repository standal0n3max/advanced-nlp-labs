"""Ленивая загрузка навыков (skills).

В системной инструкции — только метаданные (name + description). Полный текст
`SKILL.md` читается инструментом `load_skill` по требованию.
"""

from __future__ import annotations

from pathlib import Path

from beartype import beartype
from langchain_core.tools import BaseTool, tool

from anlp_core.config import Settings, get_settings
from anlp_core.paths import safe_path


@beartype
def skill_directories(settings: Settings | None = None) -> dict[str, Path]:
    """Карта name -> путь к SKILL.md для доступных навыков."""
    cfg = settings if settings is not None else get_settings()
    result: dict[str, Path] = {}
    if cfg.skills_dir.is_dir():
        for child in sorted(cfg.skills_dir.iterdir()):
            skill_file = child / "SKILL.md"
            if child.is_dir() and skill_file.is_file():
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
def skills_metadata(settings: Settings | None = None) -> list[tuple[str, str]]:
    """Метаданные навыков: (name, description) для системной инструкции."""
    cfg = settings if settings is not None else get_settings()
    metadata: list[tuple[str, str]] = []
    for name, path in skill_directories(cfg).items():
        _, description = _parse_front_matter(path.read_text(encoding="utf-8"))
        metadata.append((name, description or "(описание не задано)"))
    return metadata


def build_skill_tool(settings: Settings | None = None) -> BaseTool:
    """Собрать инструмент `load_skill` с ленивым чтением текста навыка."""
    cfg = settings if settings is not None else get_settings()

    @tool
    def load_skill(name: str) -> str:
        """Загрузить полный текст навыка по имени (например, organize_files)."""
        directories = skill_directories(cfg)
        if name not in directories:
            available = ", ".join(sorted(directories)) or "нет"
            return f"ERROR: неизвестный навык '{name}'. Доступны: {available}"
        # Навыки лежат в skills/, вне workspace; читаем напрямую по известному пути.
        path = safe_path(cfg.skills_dir, name + "/SKILL.md", must_exist=True)
        return str(path.read_text(encoding="utf-8"))

    return load_skill
