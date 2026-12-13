"""Safe paths: normalization, symlink resolution, and containment inside a root.

Core guarantee of the labs: every file tool operates only inside an allowed root
(the workspace). Absolute paths outside the root, `../`, and symlink escapes are
rejected.
"""

from __future__ import annotations

from pathlib import Path

from beartype import beartype


class PathEscapeError(ValueError):
    """The path leaves the allowed root or has a forbidden shape."""


@beartype
def safe_path(root: Path, candidate: str, *, must_exist: bool = False) -> Path:
    """Resolve `candidate` inside `root`, otherwise raise `PathEscapeError`.

    - Absolute paths are interpreted relative to `root` (the leading `/` is
      stripped), so they cannot leave the root.
    - Symlinks are resolved: escaping through a link is rejected.
    - With `must_exist=True`, a missing file is an error.
    """
    if candidate.strip() == "":
        raise PathEscapeError("empty path")

    root_resolved = root.resolve()
    raw = candidate.strip().lstrip("/\\")

    # Build the path inside the root and normalize it (without touching the file
    # system when the file does not exist yet: resolve() on a missing tail is
    # safe in 3.11).
    joined = (root_resolved / raw).resolve()

    if joined != root_resolved and root_resolved not in joined.parents:
        raise PathEscapeError(f"path outside the allowed root: {candidate}")

    if must_exist and not joined.exists():
        raise FileNotFoundError(f"file not found: {candidate}")

    return joined


@beartype
def relative_to_root(root: Path, path: Path) -> str:
    """Return the path relative to the root in POSIX form (for the catalog and ES)."""
    root_resolved = root.resolve()
    path_resolved = path.resolve()
    if path_resolved != root_resolved and root_resolved not in path_resolved.parents:
        raise PathEscapeError(f"path outside the root: {path}")
    return path_resolved.relative_to(root_resolved).as_posix()
