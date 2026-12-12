"""Безопасные пути: нормализация, разрешение symlink и удержание внутри корня.

Ключевая гарантия лабы: любой файловый инструмент работает только внутри
разрешённого корня (workspace). Абсолютные пути вне корня, `../` и symlink-побег
отклоняются.
"""

from __future__ import annotations

from pathlib import Path

from beartype import beartype


class PathEscapeError(ValueError):
    """Путь выходит за пределы разрешённого корня или имеет запрещённый вид."""


@beartype
def safe_path(root: Path, candidate: str, *, must_exist: bool = False) -> Path:
    """Разрешить путь `candidate` внутри `root`, иначе поднять `PathEscapeError`.

    - Абсолютные пути интерпретируются как путь относительно `root` (ведущий `/`
      отбрасывается), что не позволяет выйти за корень.
    - Симлинки разрешаются: побег через ссылку отклоняется.
    - При `must_exist=True` отсутствующий файл — ошибка.
    """
    if candidate.strip() == "":
        raise PathEscapeError("Пустой путь")

    root_resolved = root.resolve()
    raw = candidate.strip().lstrip("/\\")

    # Собираем путь внутри корня и нормализуем (без обращения к файловой системе,
    # если файла ещё нет: resolve() на несуществующем хвосте безопасен в 3.11).
    joined = (root_resolved / raw).resolve()

    if joined != root_resolved and root_resolved not in joined.parents:
        raise PathEscapeError(f"Путь вне разрешённого корня: {candidate}")

    if must_exist and not joined.exists():
        raise FileNotFoundError(f"Файл не найден: {candidate}")

    return joined


@beartype
def relative_to_root(root: Path, path: Path) -> str:
    """Вернуть путь относительно корня в POSIX-виде (для каталога и ES)."""
    root_resolved = root.resolve()
    path_resolved = path.resolve()
    if path_resolved != root_resolved and root_resolved not in path_resolved.parents:
        raise PathEscapeError(f"Путь вне корня: {path}")
    return path_resolved.relative_to(root_resolved).as_posix()
