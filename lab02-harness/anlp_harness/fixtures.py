"""Deterministic web-research fixtures: an index of ≥50 URLs and a local HTTP server.

Purpose:
- a **search index** of ≥50 URLs for load and CI runs without network;
- **HTTP pages** for the local server: ordinary pages, a **redirect**, an
  **unavailable** page, and a **large** response;
- determinism: the same query always yields the same result.

The fixtures are used when `FIXTURE_BASE_URL` is set (or fixture mode is explicitly
enabled): the real network is then unnecessary. The search result format matches
`ddgs`: a list of dicts `{"title", "href", "body"}`.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

from beartype import beartype

# Topics of the fixture pages: search/indexes/embeddings/agents/context.
FIXTURE_TOPICS: tuple[str, ...] = (
    "search",
    "ranking",
    "indexing",
    "embeddings",
    "vector search",
    "hybrid retrieval",
    "reranking",
    "context window",
    "compaction",
    "agent memory",
)


@beartype
def fixture_pages(count: int = 60) -> list[dict[str, str]]:
    """Generate a deterministic list of pages (title/href/body).

    Each record is unique by URL; the body carries the topic and a number so facts
    are verifiable and distinguishable.
    """
    pages: list[dict[str, str]] = []
    for index in range(1, count + 1):
        topic = FIXTURE_TOPICS[(index - 1) % len(FIXTURE_TOPICS)]
        slug = topic.replace(" ", "-")
        pages.append(
            {
                "title": f"{topic.title()} — overview {index}",
                "href": f"https://fixtures.local/{slug}/page-{index}.html",
                "body": (
                    f"Material on the topic \"{topic}\" (document {index}). "
                    f"Key aspects, limitations, and contested claims of the topic {topic}."
                ),
            }
        )
    return pages


@dataclass
class FixtureSearch:
    """A deterministic search backend over the fixture index.

    Returns results in `ddgs` format: `{"title", "href", "body"}`.
    A match is any query word appearing in the topic/body.
    """

    pages: list[dict[str, str]] = field(default_factory=lambda: fixture_pages())

    @beartype
    def search(self, query: str, *, max_results: int = 10) -> list[dict[str, str]]:
        """Find pages for a query (deterministic order — by href)."""
        terms = [term for term in query.lower().split() if term]
        matches: list[dict[str, str]] = []
        for page in self.pages:
            haystack = f"{page['title']} {page['body']}".lower()
            if not terms or any(term in haystack for term in terms):
                matches.append(dict(page))
        matches.sort(key=lambda item: item["href"])
        return matches[:max_results]


# Content of the fixture HTTP responses (used by the local server).
def _large_body() -> str:
    """Generate a large HTML response (to test the byte limit)."""
    rows = "\n".join(f"<p>line {i} with useful text to test the limit</p>" for i in range(4000))
    return f"<html><body><h1>Large page</h1>\n{rows}\n</body></html>"


def _page_body(slug: str) -> str:
    """Generate an ordinary page by slug."""
    title = slug.replace("-", " ").title()
    return (
        f"<html><body><h1>{title}</h1>"
        f"<p>Verified fact of page {slug}: the topic is covered with limitations.</p>"
        f"</body></html>"
    )


class _FixtureHandler(BaseHTTPRequestHandler):
    """The fixture HTTP handler: pages, redirect, unavailable, large."""

    def _send(self, code: int, body: str, *, location: str | None = None) -> None:
        """Send a response with a body and an optional Location header."""
        payload = body.encode("utf-8")
        self.send_response(code)
        if location is not None:
            self.send_header("Location", location)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    def do_GET(self) -> None:  # noqa: N802 - name fixed by the protocol
        """Handle GET: pages, redirect, 404/500, large page."""
        path = self.path.split("?", 1)[0]
        if path == "/redirect":
            self._send(302, "", location="/page/search")
        elif path == "/unavailable":
            self._send(503, "<html><body>Service unavailable</body></html>")
        elif path == "/large":
            self._send(200, _large_body())
        elif path == "/page/loop":
            self._send(302, "", location="/page/loop")
        elif path.startswith("/page/"):
            slug = path[len("/page/") :] or "search"
            self._send(200, _page_body(slug))
        else:
            self._send(404, "<html><body>Not found</body></html>")

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - base class signature
        """Silence the server log in tests."""
        return


@dataclass
class FixtureServer:
    """A local fixture HTTP server with lifecycle management."""

    server: HTTPServer
    thread: threading.Thread

    @property
    def base_url(self) -> str:
        """The server base URL (http://host:port)."""
        host, port = str(self.server.server_address[0]), int(self.server.server_address[1])
        return f"http://{host}:{port}"

    @beartype
    def stop(self) -> None:
        """Stop the server."""
        self.server.shutdown()


@beartype
def start_fixture_server() -> FixtureServer:
    """Start the local fixture HTTP server on a free port."""
    server = HTTPServer(("127.0.0.1", 0), _FixtureHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return FixtureServer(server=server, thread=thread)


__all__ = [
    "FIXTURE_TOPICS",
    "FixtureSearch",
    "FixtureServer",
    "fixture_pages",
    "start_fixture_server",
]
