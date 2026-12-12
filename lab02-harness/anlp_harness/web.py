"""Независимый веб-ресёрч: `web_search`, `web_fetch`, очередь URL, кэш, лимиты.

ТЗ Lab 02 («Independent web search/research», «Web requests»):
- `web_search(query)` — реальный `ddgs` (DuckDuckGo, без ключа); при заданном
  `FIXTURE_BASE_URL` — детерминированный фикстурный бэкенд;
- `web_fetch(url)` — чтение полной страницы с лимитами байт/редиректов/ретраев;
  **кэш-попадание не тратит сеть**;
- очередь URL `pending|running|done|error` с дедупликацией и причиной отклонения;
- лимит поисковых вызовов (`web_searches`) считается **отдельно** от HTTP-запросов
  (`web_fetches`), включая ретраи и редиректы;
- перед запросом проверяем остаток бюджета; при исчерпании — сохраняем очередь.

Сеть изолирована в одном месте: `WebStack`. Инструменты — тонкие обёртки над ним.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast
from urllib.parse import urldefrag, urljoin, urlparse

import httpx
from beartype import beartype
from langchain_core.tools import BaseTool, tool

from anlp_harness.budgets import BudgetLedger
from anlp_harness.cancel import CancellationToken
from anlp_harness.config import HarnessSettings
from anlp_harness.fixtures import FixtureSearch
from anlp_harness.state import StateStore

USER_AGENT = "anlp-harness-lab02/0.1"


@beartype
def normalize_url(url: str) -> str:
    """Нормализовать URL: убрать фрагмент и хвостовой слэш пути."""
    base, _ = urldefrag(url.strip())
    parsed = urlparse(base)
    path = parsed.path
    if path.endswith("/") and len(path) > 1:
        path = path.rstrip("/")
    return parsed._replace(path=path, params="").geturl()


@beartype
def cache_key(url: str) -> str:
    """Стабильный ключ кэша по нормализованному URL."""
    return hashlib.sha256(normalize_url(url).encode("utf-8")).hexdigest()


@dataclass
class FetchResult:
    """Результат чтения страницы: статус, текст, редиректы, байты, кэш."""

    ok: bool
    url: str
    final_url: str
    status: int
    text: str
    bytes_count: int
    redirects: int
    retries: int
    cache_hit: bool
    error: str = ""


@dataclass
class WebStack:
    """Единая точка сетевого доступа: поиск, чтение, очередь, кэш, бюджет.

    - `fixture_base_url` непустой → поиск и чтение идут по локальным фикстурам
      (детерминированно, без сети);
    - `cache_dir` — каталог кэша прочитанных страниц (кэш-попадание не тратит сеть);
    - все запросы заряжаются в `ledger` (`web_searches`/`web_fetches`).
    """

    settings: HarnessSettings
    ledger: BudgetLedger
    state: StateStore
    token: CancellationToken
    task_id: str
    cache_dir: Path
    fixture_base_url: str = ""
    fixture_search: FixtureSearch = field(default_factory=FixtureSearch)

    def __post_init__(self) -> None:
        """Подготовить каталог кэша."""
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    # --- поиск ---

    def _fixture_mode(self) -> bool:
        """Включён ли фикстурный режим (детерминированный, без сети)."""
        return self.fixture_base_url.strip() != ""

    def _rewrite_to_fixture(self, href: str) -> str:
        """Переписать канонический фикстурный URL на локальный сервер фикстур."""
        parsed = urlparse(href)
        # href вида https://fixtures.local/<slug>/page-<n>.html -> <base>/page/<slug>/page-<n>.html
        tail = parsed.path.lstrip("/")
        return f"{self.fixture_base_url.rstrip('/')}/page/{tail}"

    @beartype
    def search(self, query: str, *, max_results: int | None = None) -> dict[str, Any]:
        """Выполнить поиск; вернуть результаты и обновить очередь/историю.

        Результаты: `{ok, query, results: [{title, url, snippet, selected}], remaining_searches}`.
        """
        if self.token.is_cancelled():
            return self._error("cancelled", query=query, reason=self.token.cancel_reason())
        limit = max_results if max_results is not None else self.settings.web_search_max_results
        if not self.ledger.charge("web_searches"):
            self._save_pending_queue()
            return self._error("budget_web_searches_exhausted", query=query)

        self.state.add_search_query(self.task_id, query)
        raw = self._raw_search(query, limit=limit)
        results: list[dict[str, Any]] = []
        for item in raw:
            href = str(item.get("href", ""))
            if not href:
                continue
            url = self._rewrite_to_fixture(href) if self._fixture_mode() else normalize_url(href)
            is_new = self.state.add_url(self.task_id, url, discovered_query=query)
            results.append(
                {
                    "title": str(item.get("title", "")),
                    "url": url,
                    "snippet": str(item.get("body", ""))[:300],
                    "new": is_new,
                }
            )
        return {
            "ok": True,
            "query": query,
            "results": results,
            "count": len(results),
            "remaining_searches": self.ledger.remaining("web_searches"),
        }

    def _raw_search(self, query: str, *, limit: int) -> list[dict[str, str]]:
        """Сырой поиск: фикстуры или реальный `ddgs` (с конечными ретраями)."""
        if self._fixture_mode():
            return self.fixture_search.search(query, max_results=limit)
        from ddgs import DDGS  # pyright: ignore[reportMissingTypeStubs, reportUnknownVariableType]

        last_error = ""
        for attempt in range(self.settings.web_fetch_retries + 1):
            try:
                engine: Any = DDGS(timeout=int(self.settings.web_search_timeout))
                with engine:
                    raw: Any = engine.text(query, max_results=limit)
                return [dict(item) for item in raw]
            except Exception as exc:  # noqa: BLE001 - сеть/провайдер нестабильны
                last_error = str(exc)
                if attempt < self.settings.web_fetch_retries:
                    time.sleep(0.2 * (attempt + 1))
        raise RuntimeError(f"Поиск недоступен: {last_error}")

    # --- чтение ---

    @beartype
    def fetch(self, url: str) -> dict[str, Any]:
        """Прочитать страницу с лимитами; обновить очередь; учесть кэш и бюджет."""
        if self.token.is_cancelled():
            return self._error("cancelled", url=url, reason=self.token.cancel_reason())
        normalized = normalize_url(url)
        if self.state.url_record(self.task_id, normalized) is None:
            self.state.add_url(self.task_id, normalized, discovered_query="direct")

        cached = self._read_cache(normalized)
        if cached is not None:
            self.state.update_url(
                self.task_id,
                normalized,
                status="done",
                http_status=cached["status"],
                final_url=cached["final_url"],
                bytes_count=cached["bytes"],
                redirects=cached["redirects"],
                cache_hit=True,
            )
            return self._fetch_payload(cached, cache_hit=True, remaining=self.ledger.remaining("web_fetches"))

        if not self.ledger.charge("web_fetches"):
            self._save_pending_queue()
            return self._error("budget_web_fetches_exhausted", url=url)

        self.state.update_url(self.task_id, normalized, status="running")
        result = self._fetch_network(normalized)
        if result.ok:
            self._write_cache(normalized, result)
            self.state.update_url(
                self.task_id,
                normalized,
                status="done",
                http_status=result.status,
                final_url=result.final_url,
                bytes_count=result.bytes_count,
                redirects=result.redirects,
                retries=result.retries,
            )
        else:
            self.state.update_url(
                self.task_id,
                normalized,
                status="error",
                http_status=result.status,
                final_url=result.final_url,
                redirects=result.redirects,
                retries=result.retries,
            )
        payload = self._fetch_payload(
            {
                "ok": result.ok,
                "url": normalized,
                "final_url": result.final_url,
                "status": result.status,
                "text": result.text,
                "bytes": result.bytes_count,
                "redirects": result.redirects,
                "retries": result.retries,
                "error": result.error,
            },
            cache_hit=False,
            remaining=self.ledger.remaining("web_fetches"),
        )
        return payload

    def _fetch_network(self, url: str) -> FetchResult:
        """Сетевой запрос с редиректами (вручную) и ретраями с backoff."""
        max_bytes = self.settings.web_fetch_max_bytes
        max_redirects = self.settings.web_fetch_max_redirects
        last_error = ""
        for attempt in range(self.settings.web_fetch_retries + 1):
            redirects = 0
            current = url
            try:
                with httpx.Client(
                    follow_redirects=False,
                    timeout=self.settings.web_fetch_timeout,
                    headers={"User-Agent": USER_AGENT},
                ) as client:
                    while True:
                        response = client.get(current)
                        if response.status_code in (301, 302, 303, 307, 308):
                            location = response.headers.get("Location")
                            if not location:
                                break
                            if redirects >= max_redirects:
                                return FetchResult(
                                    ok=False,
                                    url=url,
                                    final_url=current,
                                    status=response.status_code,
                                    text="",
                                    bytes_count=0,
                                    redirects=redirects,
                                    retries=attempt,
                                    cache_hit=False,
                                    error="Слишком много редиректов",
                                )
                            current = urljoin(current, location)
                            redirects += 1
                            continue
                        body = response.content[:max_bytes]
                        text = body.decode("utf-8", errors="replace")
                        ok = 200 <= response.status_code < 400
                        return FetchResult(
                            ok=ok,
                            url=url,
                            final_url=str(response.url),
                            status=response.status_code,
                            text=text,
                            bytes_count=len(body),
                            redirects=redirects,
                            retries=attempt,
                            cache_hit=False,
                            error="" if ok else f"HTTP {response.status_code}",
                        )
                # Редирект без Location — считаем ошибкой.
                return FetchResult(
                    ok=False,
                    url=url,
                    final_url=current,
                    status=0,
                    text="",
                    bytes_count=0,
                    redirects=redirects,
                    retries=attempt,
                    cache_hit=False,
                    error="Редирект без Location",
                )
            except (httpx.TimeoutException, httpx.HTTPError) as exc:
                last_error = str(exc)
                if attempt < self.settings.web_fetch_retries:
                    time.sleep(0.2 * (attempt + 1))
        return FetchResult(
            ok=False,
            url=url,
            final_url=url,
            status=0,
            text="",
            bytes_count=0,
            redirects=0,
            retries=self.settings.web_fetch_retries,
            cache_hit=False,
            error=last_error or "Не удалось прочитать",
        )

    # --- кэш ---

    def _cache_path(self, url: str) -> Path:
        """Путь файла кэша для URL."""
        return self.cache_dir / f"{cache_key(url)}.json"

    def _read_cache(self, url: str) -> dict[str, Any] | None:
        """Прочитать кэш страницы (`None`, если нет)."""
        path = self._cache_path(url)
        if not path.exists():
            return None
        try:
            raw: Any = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
        if not isinstance(raw, dict):
            return None
        return cast("dict[str, Any]", raw)

    def _write_cache(self, url: str, result: FetchResult) -> None:
        """Записать страницу в кэш (атомарно)."""
        payload = {
            "ok": result.ok,
            "url": result.url,
            "final_url": result.final_url,
            "status": result.status,
            "text": result.text,
            "bytes": result.bytes_count,
            "redirects": result.redirects,
            "retries": result.retries,
        }
        path = self._cache_path(url)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)

    # --- вспомогательное ---

    def _fetch_payload(
        self, data: dict[str, Any], *, cache_hit: bool, remaining: int
    ) -> dict[str, Any]:
        """Собрать JSON-ответ чтения с признаком кэша и остатком бюджета."""
        return {
            "ok": bool(data.get("ok", False)),
            "url": data.get("url", ""),
            "final_url": data.get("final_url", ""),
            "status": int(data.get("status", 0)),
            "text": data.get("text", ""),
            "bytes": int(data.get("bytes", 0)),
            "redirects": int(data.get("redirects", 0)),
            "retries": int(data.get("retries", 0)),
            "cache_hit": cache_hit,
            "error": data.get("error", ""),
            "remaining_fetches": remaining,
        }

    def _save_pending_queue(self) -> None:
        """Сохранить очередь при остановке (очередь уже в SQLite — фиксируем причину)."""
        self.state.add_error(self.task_id, "web budget exhausted; queue saved")

    def _error(self, kind: str, **fields: Any) -> dict[str, Any]:
        """Собрать JSON-ответ об ошибке/остановке."""
        return {"ok": False, "error": kind, **fields}


@beartype
def build_web_tools(stack: WebStack) -> list[BaseTool]:
    """Собрать инструменты `web_search` и `web_fetch` поверх `WebStack`."""

    @tool
    def web_search(query: str) -> str:
        """Найти источники в вебе по запросу. Возвращает URL, заголовки и сниппеты."""
        return json.dumps(stack.search(query), ensure_ascii=False)

    @tool
    def web_fetch(url: str) -> str:
        """Прочитать полную страницу по URL (сниппет не считается доказательством)."""
        return json.dumps(stack.fetch(url), ensure_ascii=False)

    return [web_search, web_fetch]


__all__ = ["FetchResult", "WebStack", "build_web_tools", "cache_key", "normalize_url"]
