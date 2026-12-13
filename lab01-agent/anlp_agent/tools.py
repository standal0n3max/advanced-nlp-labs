"""Eight typed file tools for Lab 01.

All paths are confined to the workspace (`workspace/`): absolute paths outside the
root, `../`, and symlink escapes are rejected. Every tool returns a consistent
success/error result and caps the output size.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

import httpx
from beartype import beartype
from langchain_core.tools import tool

from anlp_core.config import Settings, get_settings
from anlp_core.paths import PathEscapeError, relative_to_root, safe_path


def _ok(**fields: Any) -> str:
    """Build a JSON success response."""
    return json.dumps({"ok": True, **fields}, ensure_ascii=False)


def _err(message: str, **fields: Any) -> str:
    """Build a JSON error response."""
    return json.dumps({"ok": False, "error": message, **fields}, ensure_ascii=False)


@beartype
def _truncate(text: str, limit: int) -> tuple[str, bool]:
    """Truncate `text` to `limit` characters; return the text and the truncation flag."""
    if len(text) <= limit:
        return text, False
    return text[:limit], True


@beartype
def _resolve(root: Path, path: str, *, must_exist: bool) -> Path:
    """Wrapper over safe_path: turns PathEscapeError into a readable form."""
    return safe_path(root, path, must_exist=must_exist)


@beartype
def _workspace() -> tuple[Settings, Path]:
    """Return the settings and the workspace root."""
    settings = get_settings()
    root = settings.workspace_root
    root.mkdir(parents=True, exist_ok=True)
    return settings, root


def build_tools(
    settings: Settings | None = None, root_override: Path | None = None
) -> list[Any]:
    """Build the eight file tools bound to the workspace.

    `root_override` sets the root explicitly (used in tests); by default it is
    `settings.workspace_root`.
    """
    cfg = settings if settings is not None else get_settings()
    root = root_override if root_override is not None else cfg.workspace_root
    root.mkdir(parents=True, exist_ok=True)
    limit = cfg.max_tool_output_chars

    @tool
    def read(path: str) -> str:
        """Read a whole text file. Returns the path, text, and truncation flag."""
        try:
            target = _resolve(root, path, must_exist=True)
            if not target.is_file():
                return _err("not a file", path=path)
            text, truncated = _truncate(target.read_text(encoding="utf-8"), limit)
            return _ok(path=relative_to_root(root, target), text=text, truncated=truncated)
        except (PathEscapeError, FileNotFoundError, UnicodeDecodeError, OSError) as exc:
            return _err(str(exc), path=path)

    @tool
    def head(path: str, n: int = 10) -> str:
        """Return the first n lines of a file. For short files, all lines."""
        if n <= 0:
            return _err("n must be a positive integer", path=path, n=n)
        try:
            target = _resolve(root, path, must_exist=True)
            lines = target.read_text(encoding="utf-8").splitlines()
            selected = lines[:n]
            text, truncated = _truncate("\n".join(selected), limit)
            return _ok(
                path=relative_to_root(root, target),
                lines=len(selected),
                total_lines=len(lines),
                text=text,
                truncated=truncated,
            )
        except (PathEscapeError, FileNotFoundError, UnicodeDecodeError, OSError) as exc:
            return _err(str(exc), path=path)

    @tool
    def tail(path: str, n: int = 10) -> str:
        """Return the last n lines of a file in original order. An empty file yields an empty result."""
        if n <= 0:
            return _err("n must be a positive integer", path=path, n=n)
        try:
            target = _resolve(root, path, must_exist=True)
            lines = target.read_text(encoding="utf-8").splitlines()
            selected = lines[-n:] if lines else []
            text, truncated = _truncate("\n".join(selected), limit)
            return _ok(
                path=relative_to_root(root, target),
                lines=len(selected),
                total_lines=len(lines),
                text=text,
                truncated=truncated,
            )
        except (PathEscapeError, FileNotFoundError, UnicodeDecodeError, OSError) as exc:
            return _err(str(exc), path=path)

    @tool
    def grep(pattern: str, path: str, recursive: bool = False, max_matches: int = 100) -> str:
        """Find a literal substring in a file or folder. Returns path, 1-based line number, and text."""
        if max_matches <= 0:
            return _err("max_matches must be positive", path=path)
        if pattern == "":
            return _err("empty search pattern", path=path)
        try:
            target = _resolve(root, path, must_exist=True)
        except (PathEscapeError, FileNotFoundError, OSError) as exc:
            return _err(str(exc), path=path)

        files: list[Path] = []
        if target.is_dir():
            files = sorted(target.rglob("*.md") if recursive else target.glob("*.md"))
            files += sorted(target.rglob("*.txt") if recursive else target.glob("*.txt"))
        else:
            files = [target]

        matches: list[dict[str, Any]] = []
        remaining = 0
        for file in files:
            if not file.is_file():
                continue
            try:
                for line_no, line in enumerate(file.read_text(encoding="utf-8").splitlines(), 1):
                    if pattern in line:
                        if len(matches) < max_matches:
                            matches.append(
                                {
                                    "path": relative_to_root(root, file),
                                    "line": line_no,
                                    "text": line[:500],
                                }
                            )
                        else:
                            remaining += 1
            except (UnicodeDecodeError, OSError):
                continue
        return _ok(matches=matches, count=len(matches), remaining=remaining)

    @tool
    def ls(path: str = ".") -> str:
        """List one folder level: name, type, size, in a stable order."""
        try:
            target = _resolve(root, path, must_exist=True)
            if not target.is_dir():
                return _err("not a folder", path=path)
            entries: list[dict[str, Any]] = []
            for child in sorted(target.iterdir(), key=lambda item: item.name):
                if child.is_dir():
                    entries.append({"name": child.name, "type": "dir"})
                elif child.is_file():
                    entries.append(
                        {"name": child.name, "type": "file", "size": child.stat().st_size}
                    )
            return _ok(path=relative_to_root(root, target), entries=entries, count=len(entries))
        except (PathEscapeError, FileNotFoundError, OSError) as exc:
            return _err(str(exc), path=path)

    @tool
    def write(path: str, content: str, mode: Literal["overwrite", "append"] = "overwrite") -> str:
        """Write UTF-8 text (overwrite/append), creating parent folders inside the workspace."""
        try:
            target = _resolve(root, path, must_exist=False)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a" if mode == "append" else "w", encoding="utf-8") as handle:
                handle.write(content)
            return _ok(
                path=relative_to_root(root, target),
                bytes=target.stat().st_size,
                mode=mode,
            )
        except (PathEscapeError, OSError) as exc:
            return _err(str(exc), path=path)

    @tool
    def move(source: str, destination: str) -> str:
        """Move a file (input -> data or between data folders). Never overwrites silently."""
        try:
            src = _resolve(root, source, must_exist=True)
            dst = _resolve(root, destination, must_exist=False)
            if not src.is_file():
                return _err("source is not a file", source=source)
            if dst.exists():
                return _err(
                    "name conflict: the destination already exists",
                    source=source,
                    destination=destination,
                )
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.replace(dst)
            return _ok(
                source=relative_to_root(root, src),
                destination=relative_to_root(root, dst),
            )
        except (PathEscapeError, FileNotFoundError, OSError) as exc:
            return _err(str(exc), source=source, destination=destination)

    @tool
    def web_fetch(url: str) -> str:
        """Fetch a text/HTML URL with a timeout and size limit. Returns URL, status, text, truncation."""
        if not url.startswith(("http://", "https://")):
            return _err("only http/https URLs are supported", url=url)
        try:
            response = httpx.get(
                url,
                timeout=cfg.web_fetch_timeout,
                follow_redirects=True,
                headers={"User-Agent": "anlp-agent-lab01/0.1"},
            )
        except httpx.TimeoutException:
            return _err("request timed out", url=url)
        except httpx.HTTPError as exc:
            return _err(f"HTTP error: {exc}", url=url)

        body = response.content[: cfg.web_fetch_max_bytes]
        text, truncated = _truncate(body.decode("utf-8", errors="replace"), limit)
        return _ok(
            url=url,
            final_url=str(response.url),
            status=response.status_code,
            text=text,
            truncated=truncated,
        )

    return [read, head, tail, grep, ls, write, move, web_fetch]
