"""Contracts of the eight file tools and path safety."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
from anlp_core.config import Settings
from langchain_core.tools import BaseTool
from anlp_agent.tools import build_tools


def _settings() -> Settings:
    """Settings from the environment (the workspace is set by a separate root)."""
    return Settings()


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """A ready workspace with fixed files."""
    (tmp_path / "input").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "input" / "notes.md").write_text(
        "line one\nline two search term\nline three\n", encoding="utf-8"
    )
    (tmp_path / "input" / "empty.md").write_text("", encoding="utf-8")
    return tmp_path


@pytest.fixture
def tools(workspace: Path) -> dict[str, BaseTool]:
    """Tools bound to a temporary workspace."""
    built = build_tools(_settings(), root_override=workspace)
    return {tool.name: tool for tool in built}


@pytest.fixture
def slow_tools(workspace: Path) -> dict[str, BaseTool]:
    """Tools with a short web_fetch timeout (to test the timeout)."""
    cfg = Settings(WEB_FETCH_TIMEOUT=0.5)
    built = build_tools(cfg, root_override=workspace)
    return {tool.name: tool for tool in built}


def _call(tool: BaseTool, **kwargs: Any) -> dict[str, Any]:
    """Call a tool and parse the JSON result."""
    result: str = tool.invoke(kwargs)
    parsed: dict[str, Any] = json.loads(result)
    return parsed


def test_read_returns_text_and_path(tools: dict[str, BaseTool]) -> None:
    result = _call(tools["read"], path="input/notes.md")
    assert result["ok"] is True
    assert result["path"] == "input/notes.md"
    assert "line two search term" in result["text"]
    assert result["truncated"] is False


def test_head_and_tail(tools: dict[str, BaseTool]) -> None:
    head = _call(tools["head"], path="input/notes.md", n=1)
    assert head["text"] == "line one"
    assert head["total_lines"] == 3
    tail = _call(tools["tail"], path="input/notes.md", n=1)
    assert tail["text"] == "line three"


def test_tail_empty_file(tools: dict[str, BaseTool]) -> None:
    result = _call(tools["tail"], path="input/empty.md", n=5)
    assert result["ok"] is True
    assert result["text"] == ""
    assert result["total_lines"] == 0


def test_invalid_n(tools: dict[str, BaseTool]) -> None:
    assert _call(tools["head"], path="input/notes.md", n=0)["ok"] is False
    assert _call(tools["tail"], path="input/notes.md", n=-3)["ok"] is False


def test_grep_line_numbers(tools: dict[str, BaseTool]) -> None:
    result = _call(tools["grep"], pattern="search", path="input")
    assert result["ok"] is True
    assert result["count"] == 1
    assert result["matches"][0]["line"] == 2
    assert result["matches"][0]["path"] == "input/notes.md"


def test_grep_max_matches_and_remaining(tools: dict[str, BaseTool]) -> None:
    result = _call(tools["grep"], pattern="line", path="input/notes.md", max_matches=1)
    assert result["count"] == 1
    assert result["remaining"] == 2


def test_ls_stable_order(tools: dict[str, BaseTool]) -> None:
    result = _call(tools["ls"], path="input")
    assert result["ok"] is True
    names = [entry["name"] for entry in result["entries"]]
    assert names == sorted(names)
    types = {entry["name"]: entry["type"] for entry in result["entries"]}
    assert types["notes.md"] == "file"


def test_write_creates_parents(tools: dict[str, BaseTool], workspace: Path) -> None:
    result = _call(tools["write"], path="data/topic/new.md", content="hello")
    assert result["ok"] is True
    assert (workspace / "data" / "topic" / "new.md").read_text() == "hello"


def test_write_append(tools: dict[str, BaseTool], workspace: Path) -> None:
    _call(tools["write"], path="data/log.md", content="a")
    _call(tools["write"], path="data/log.md", content="b", mode="append")
    assert (workspace / "data" / "log.md").read_text() == "ab"


def test_move_and_conflict(tools: dict[str, BaseTool], workspace: Path) -> None:
    moved = _call(tools["move"], source="input/notes.md", destination="data/notes.md")
    assert moved["ok"] is True
    assert not (workspace / "input" / "notes.md").exists()
    assert (workspace / "data" / "notes.md").exists()
    # Moving again onto a taken name is a conflict; the file is not lost.
    (workspace / "input" / "notes.md").write_text("other", encoding="utf-8")
    conflict = _call(tools["move"], source="input/notes.md", destination="data/notes.md")
    assert conflict["ok"] is False
    assert (workspace / "input" / "notes.md").read_text() == "other"


def test_missing_file(tools: dict[str, BaseTool]) -> None:
    assert _call(tools["read"], path="input/nope.md")["ok"] is False


def test_path_escape_dotdot(tools: dict[str, BaseTool]) -> None:
    assert _call(tools["read"], path="../secret.md")["ok"] is False
    assert _call(tools["write"], path="../../escape.md", content="x")["ok"] is False


def test_path_escape_symlink(tools: dict[str, BaseTool], workspace: Path) -> None:
    outside = workspace.parent / "outside-secret.md"
    outside.write_text("secret", encoding="utf-8")
    (workspace / "input" / "link.md").symlink_to(outside)
    result = _call(tools["read"], path="input/link.md")
    assert result["ok"] is False


class _Handler(BaseHTTPRequestHandler):
    """A minimal server for testing web_fetch."""

    def do_GET(self) -> None:  # noqa: N802 - name fixed by the protocol
        if self.path == "/ok":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"hello web")
        elif self.path == "/slow":
            # Sleep longer than the client timeout to exercise it.
            time.sleep(1.5)
            try:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"late")
            except (BrokenPipeError, ConnectionResetError):
                # The client already dropped the connection on timeout: expected.
                pass
        elif self.path == "/error":
            self.send_response(500)
            self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - base class signature
        """Silence the server log in tests."""
        return


@pytest.fixture
def http_server() -> Iterator[str]:
    """A local HTTP server on a free port."""
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = str(server.server_address[0]), int(server.server_address[1])
    yield f"http://{host}:{port}"
    server.shutdown()


def test_web_fetch_success(tools: dict[str, BaseTool], http_server: str) -> None:
    result = _call(tools["web_fetch"], url=f"{http_server}/ok")
    assert result["ok"] is True
    assert result["status"] == 200
    assert "hello web" in result["text"]


def test_web_fetch_http_error(tools: dict[str, BaseTool], http_server: str) -> None:
    result = _call(tools["web_fetch"], url=f"{http_server}/error")
    assert result["ok"] is True
    assert result["status"] == 500


def test_web_fetch_timeout(slow_tools: dict[str, BaseTool], http_server: str) -> None:
    """A slow response beyond the timeout → ok=False with a timeout message."""
    result = _call(slow_tools["web_fetch"], url=f"{http_server}/slow")
    assert result["ok"] is False
    assert "timed out" in result["error"]


def test_web_fetch_bad_scheme(tools: dict[str, BaseTool]) -> None:
    assert _call(tools["web_fetch"], url="ftp://example.com")["ok"] is False
