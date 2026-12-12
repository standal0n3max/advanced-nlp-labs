"""Детерминированные фикстуры веб-ресёрча: индекс ≥50 URL и локальный HTTP-сервер.

Назначение (ТЗ Lab 02, раздел «Scenarios and input data»):
- **поисковый индекс** из ≥50 URL для нагрузочных и CI-прогонов без сети;
- **HTTP-страницы** для локального сервера: обычные страницы, **редирект**,
  **недоступная** страница и **крупный** ответ;
- детерминированность: одинаковый запрос всегда даёт одинаковый результат.

Фикстуры используются, когда задан `FIXTURE_BASE_URL` (или явно включён
fixture-режим): реальная сеть при этом не нужна. Формат результата поиска
совпадает с `ddgs`: список словарей `{"title", "href", "body"}`.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

from beartype import beartype

# Темы фикстурных страниц: поиск/индексы/эмбеддинги/агенты/контекст.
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
    """Сгенерировать детерминированный список страниц (title/href/body).

    Каждая запись уникальна по URL; тело содержит тему и номер, чтобы факты были
    проверяемыми и различимыми.
    """
    pages: list[dict[str, str]] = []
    for index in range(1, count + 1):
        topic = FIXTURE_TOPICS[(index - 1) % len(FIXTURE_TOPICS)]
        slug = topic.replace(" ", "-")
        pages.append(
            {
                "title": f"{topic.title()} — обзор {index}",
                "href": f"https://fixtures.local/{slug}/page-{index}.html",
                "body": (
                    f"Материал по теме «{topic}» (документ {index}). "
                    f"Ключевые аспекты, ограничения и спорные утверждения темы {topic}."
                ),
            }
        )
    return pages


@dataclass
class FixtureSearch:
    """Детерминированный поисковый бэкенд по фикстурному индексу.

    Возвращает результаты в формате `ddgs`: `{"title", "href", "body"}`.
    Совпадение — по вхождению любого слова запроса в тему/тело.
    """

    pages: list[dict[str, str]] = field(default_factory=lambda: fixture_pages())

    @beartype
    def search(self, query: str, *, max_results: int = 10) -> list[dict[str, str]]:
        """Найти страницы по запросу (детерминированный порядок — по href)."""
        terms = [term for term in query.lower().split() if term]
        matches: list[dict[str, str]] = []
        for page in self.pages:
            haystack = f"{page['title']} {page['body']}".lower()
            if not terms or any(term in haystack for term in terms):
                matches.append(dict(page))
        matches.sort(key=lambda item: item["href"])
        return matches[:max_results]


# Содержимое фикстурных HTTP-ответов (используется локальным сервером).
def _large_body() -> str:
    """Сгенерировать крупный HTML-ответ (для проверки лимита байт)."""
    rows = "\n".join(f"<p>строка {i} с полезным текстом для проверки лимита</p>" for i in range(4000))
    return f"<html><body><h1>Крупная страница</h1>\n{rows}\n</body></html>"


def _page_body(slug: str) -> str:
    """Сгенерировать обычную страницу по slug."""
    title = slug.replace("-", " ").title()
    return (
        f"<html><body><h1>{title}</h1>"
        f"<p>Проверяемый факт страницы {slug}: тема раскрыта с ограничениями.</p>"
        f"</body></html>"
    )


class _FixtureHandler(BaseHTTPRequestHandler):
    """HTTP-обработчик фикстур: страницы, редирект, недоступная, крупная."""

    def _send(self, code: int, body: str, *, location: str | None = None) -> None:
        """Отправить ответ с телом и опциональным заголовком Location."""
        payload = body.encode("utf-8")
        self.send_response(code)
        if location is not None:
            self.send_header("Location", location)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    def do_GET(self) -> None:  # noqa: N802 - имя задано протоколом
        """Обработать GET: страницы, редирект, 404/500, крупная страница."""
        path = self.path.split("?", 1)[0]
        if path == "/redirect":
            self._send(302, "", location="/page/search")
        elif path == "/unavailable":
            self._send(503, "<html><body>Сервис недоступен</body></html>")
        elif path == "/large":
            self._send(200, _large_body())
        elif path == "/page/loop":
            self._send(302, "", location="/page/loop")
        elif path.startswith("/page/"):
            slug = path[len("/page/") :] or "search"
            self._send(200, _page_body(slug))
        else:
            self._send(404, "<html><body>Не найдено</body></html>")

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - сигнатура базового класса
        """Отключить логи сервера в тестах."""
        return


@dataclass
class FixtureServer:
    """Локальный HTTP-сервер фикстур с управлением жизненным циклом."""

    server: HTTPServer
    thread: threading.Thread

    @property
    def base_url(self) -> str:
        """Базовый URL сервера (http://host:port)."""
        host, port = str(self.server.server_address[0]), int(self.server.server_address[1])
        return f"http://{host}:{port}"

    @beartype
    def stop(self) -> None:
        """Остановить сервер."""
        self.server.shutdown()


@beartype
def start_fixture_server() -> FixtureServer:
    """Запустить локальный HTTP-сервер фикстур на свободном порту."""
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
