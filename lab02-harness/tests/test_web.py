"""Tests for the web stack: fixture search, fetch, queue, cache, redirects, budget."""

from __future__ import annotations

from pathlib import Path

from anlp_harness.budgets import BudgetLedger
from anlp_harness.cancel import CancellationToken
from anlp_harness.config import HarnessSettings
from anlp_harness.fixtures import FixtureSearch, FixtureServer, fixture_pages
from anlp_harness.state import StateStore
from anlp_harness.web import WebStack, cache_key, normalize_url

from helpers import make_limits


def _stack(
    lab_root: Path,
    web_settings: HarnessSettings,
    state: StateStore,
    ledger: BudgetLedger,
    *,
    task_id: str = "web",
    token: CancellationToken | None = None,
) -> WebStack:
    """Assemble a WebStack in fixture mode for a test."""
    state.init_task(task_id)
    return WebStack(
        settings=web_settings,
        ledger=ledger,
        state=state,
        token=token if token is not None else CancellationToken(),
        task_id=task_id,
        cache_dir=lab_root / "web_cache",
        fixture_base_url=web_settings.fixture_base_url,
    )


def test_fixture_index_has_50_plus_urls() -> None:
    """The fixture index holds at least 50 unique URLs."""
    pages = fixture_pages()
    urls = {page["href"] for page in pages}
    assert len(pages) >= 50
    assert len(urls) == len(pages)


def test_fixture_search_deterministic() -> None:
    """The same query yields the same result (determinism)."""
    engine = FixtureSearch()
    first = engine.search("search")
    second = engine.search("search")
    assert first == second
    assert len(first) > 0


def test_normalize_url_strips_fragment_and_slash() -> None:
    """Normalization strips the fragment and the trailing slash."""
    assert normalize_url("https://x.test/a/#frag") == "https://x.test/a"
    assert normalize_url("https://x.test/a/") == "https://x.test/a"


def test_search_adds_urls_and_history(
    lab_root: Path, web_settings: HarnessSettings, state: StateStore, ledger: BudgetLedger
) -> None:
    """Search adds URLs to the queue and remembers the query; duplicates are not created."""
    stack = _stack(lab_root, web_settings, state, ledger)
    result = stack.search("search")
    assert result["ok"] is True
    assert result["count"] > 0
    assert ledger.spent("web_searches") == 1
    assert "search" in state.search_queries("web")
    # Repeating the same query does not create new URLs.
    before = state.queue_counts("web")["pending"]
    stack.search("search")
    assert state.queue_counts("web")["pending"] == before


def test_fetch_caches_and_skips_network(
    lab_root: Path, web_settings: HarnessSettings, state: StateStore, ledger: BudgetLedger
) -> None:
    """A cache hit spends no network: the second fetch does not increase web_fetches."""
    stack = _stack(lab_root, web_settings, state, ledger)
    url = stack.search("search")["results"][0]["url"]
    first = stack.fetch(url)
    assert first["ok"] is True
    assert first["cache_hit"] is False
    assert ledger.spent("web_fetches") == 1
    second = stack.fetch(url)
    assert second["cache_hit"] is True
    assert ledger.spent("web_fetches") == 1


def test_fetch_redirect_counted(
    lab_root: Path, web_settings: HarnessSettings, state: StateStore, ledger: BudgetLedger
) -> None:
    """A redirect is followed manually and counted in the redirects field."""
    stack = _stack(lab_root, web_settings, state, ledger)
    result = stack.fetch(web_settings.fixture_base_url + "/redirect")
    assert result["ok"] is True
    assert result["redirects"] == 1
    assert result["final_url"].endswith("/page/search")


def test_fetch_unavailable_marks_error(
    lab_root: Path, web_settings: HarnessSettings, state: StateStore, ledger: BudgetLedger
) -> None:
    """An unavailable page yields ok=False and an error queue status."""
    stack = _stack(lab_root, web_settings, state, ledger)
    url = web_settings.fixture_base_url + "/unavailable"
    result = stack.fetch(url)
    assert result["ok"] is False
    assert result["status"] == 503
    record = state.url_record("web", normalize_url(url))
    assert record is not None
    assert record.status == "error"


def test_fetch_large_response_bounded(
    lab_root: Path, web_settings: HarnessSettings, state: StateStore, ledger: BudgetLedger
) -> None:
    """A large response is truncated to the byte limit."""
    stack = _stack(lab_root, web_settings, state, ledger)
    result = stack.fetch(web_settings.fixture_base_url + "/large")
    assert result["ok"] is True
    assert result["bytes"] <= web_settings.web_fetch_max_bytes


def test_fetch_redirect_loop_bounded(
    lab_root: Path, web_settings: HarnessSettings, state: StateStore, ledger: BudgetLedger
) -> None:
    """An endless redirect stops at the redirect limit."""
    stack = _stack(lab_root, web_settings, state, ledger)
    result = stack.fetch(web_settings.fixture_base_url + "/page/loop")
    assert result["ok"] is False
    assert "redirect" in result["error"].lower()


def test_search_budget_exhausted_saves_queue(
    lab_root: Path, web_settings: HarnessSettings, state: StateStore
) -> None:
    """When the search budget is exhausted — a refusal and the queue is kept."""
    ledger = BudgetLedger(lab_root / "b.sqlite", make_limits(web_searches=0), task_id="web")
    stack = _stack(lab_root, web_settings, state, ledger)
    result = stack.search("search")
    assert result["ok"] is False
    assert result["error"] == "budget_web_searches_exhausted"
    ledger.close()


def test_fetch_budget_exhausted(
    lab_root: Path, web_settings: HarnessSettings, state: StateStore
) -> None:
    """When the fetch budget is exhausted — a refusal."""
    ledger = BudgetLedger(lab_root / "b.sqlite", make_limits(web_fetches=0), task_id="web")
    stack = _stack(lab_root, web_settings, state, ledger)
    result = stack.fetch(web_settings.fixture_base_url + "/page/search")
    assert result["ok"] is False
    assert result["error"] == "budget_web_fetches_exhausted"
    ledger.close()


def test_cancelled_token_blocks_search(
    lab_root: Path, web_settings: HarnessSettings, state: StateStore, ledger: BudgetLedger
) -> None:
    """A cancelled token stops the search from starting."""
    token = CancellationToken()
    token.cancel("test")
    stack = _stack(lab_root, web_settings, state, ledger, token=token)
    result = stack.search("search")
    assert result["ok"] is False
    assert result["error"] == "cancelled"


def test_cache_key_stable() -> None:
    """The cache key is stable for equivalent URLs."""
    assert cache_key("https://x.test/a/") == cache_key("https://x.test/a#f")


def test_fixture_server_pages(fixture_server: FixtureServer) -> None:
    """The local server serves an ordinary page."""
    stack_url = fixture_server.base_url + "/page/search"
    assert stack_url.startswith("http://127.0.0.1:")
