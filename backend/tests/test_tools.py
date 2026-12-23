"""search_web / fetch_page 工具契约：mock HTTP、缓存、重试、SSRF。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest
import respx

from app.config import Settings
from app.tools import _http
from app.tools.cache import CacheEntry, build_cache_key
from app.tools.context import ToolContext
from app.tools.fetch_page import FetchPageInput, FetchPageTool
from app.tools.search_web import SearchWebInput, SearchWebTool, SearchWebOutput


class FakeCache:
    def __init__(self) -> None:
        self.data: dict[str, CacheEntry] = {}
        self.set_calls: list[dict] = []

    async def get(self, cache_key: str) -> CacheEntry | None:
        return self.data.get(cache_key)

    async def set(self, **kwargs) -> None:  # noqa: ANN003
        self.set_calls.append(kwargs)
        self.data[kwargs["cache_key"]] = CacheEntry(
            payload=kwargs["payload"],
            status=kwargs["status"],
            fetched_at=kwargs["fetched_at"],
        )


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        ip_hash_salt="test-salt",
        tavily_api_key="tavily-test",
        firecrawl_api_key="firecrawl-test",
        cookie_secure=False,
    )


@pytest.fixture
def no_sleep(monkeypatch):
    async def _sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(_http.asyncio, "sleep", _sleep)


@pytest.fixture
def public_dns(monkeypatch):
    from app.tools import ssrf_guard

    async def _resolve(_host: str) -> list[str]:
        return ["93.184.216.34"]

    monkeypatch.setattr(ssrf_guard, "_resolve_host", _resolve)


def test_cache_key_is_canonical_and_versioned() -> None:
    k1 = build_cache_key("fetch_page", {"url": "https://a.com", "render_js": True}, "v1")
    k2 = build_cache_key("fetch_page", {"render_js": True, "url": "https://a.com"}, "v1")
    k3 = build_cache_key("fetch_page", {"url": "https://a.com", "render_js": True}, "v2")
    assert k1 == k2
    assert k1 != k3
    assert len(k1) == 64


@respx.mock
async def test_search_web_parses_hits_and_uses_cache(settings: Settings) -> None:
    route = respx.post("https://api.tavily.com/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Acme Pricing",
                        "url": "https://acme.example/pricing",
                        "content": "Plans from $10",
                        "published_date": "2026-01-01",
                    },
                    {"title": "bad", "url": "ftp://ignored"},
                ]
            },
        )
    )
    cache = FakeCache()
    ctx = ToolContext(cache=cache)
    tool = SearchWebTool(settings)
    params = SearchWebInput(query="acme pricing", max_results=3)

    first = await tool.run(ctx, params)
    assert first.ok and first.data is not None
    assert first.cached is False
    assert len(first.data.hits) == 1
    hit = first.data.hits[0]
    assert hit.url == "https://acme.example/pricing"
    assert hit.rank == 1
    assert route.call_count == 1
    # 请求体包含 Tavily 参数
    sent = json.loads(route.calls[0].request.content)
    assert sent["query"] == "acme pricing"
    assert sent["max_results"] == 3
    assert cache.set_calls[0]["status"] == "ok"

    second = await tool.run(ctx, params)
    assert second.ok and second.cached is True
    assert route.call_count == 1  # 命中缓存，不再请求

    # force_refresh 跳过缓存读取
    ctx.force_refresh = True
    third = await tool.run(ctx, params)
    assert third.ok and third.cached is False
    assert route.call_count == 2


@respx.mock
async def test_search_web_missing_key_returns_source_unavailable() -> None:
    no_key_settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        ip_hash_salt="test-salt",
        tavily_api_key="",
        cookie_secure=False,
    )
    result = await SearchWebTool(no_key_settings).run(
        ToolContext(), SearchWebInput(query="x")
    )
    assert result.ok is False
    assert result.error is not None and result.error.code == "SOURCE_UNAVAILABLE"


@respx.mock
async def test_search_web_maps_403_to_blocked_without_retry(settings: Settings, no_sleep) -> None:
    route = respx.post("https://api.tavily.com/search").mock(
        return_value=httpx.Response(403, json={"error": "forbidden"})
    )
    result = await SearchWebTool(settings).run(ToolContext(), SearchWebInput(query="x"))
    assert result.ok is False
    assert result.error is not None and result.error.code == "BLOCKED"
    assert route.call_count == 1


@respx.mock
async def test_search_web_retries_on_500_then_succeeds(settings: Settings, no_sleep) -> None:
    route = respx.post("https://api.tavily.com/search").mock(
        side_effect=[
            httpx.Response(500, json={}),
            httpx.Response(200, json={"results": []}),
        ]
    )
    result = await SearchWebTool(settings).run(ToolContext(), SearchWebInput(query="x"))
    assert result.ok is True
    assert result.data is not None and result.data.hits == []
    assert route.call_count == 2


@respx.mock
async def test_fetch_page_firecrawl_parses_markdown(
    settings: Settings, public_dns
) -> None:
    route = respx.post("https://api.firecrawl.dev/v2/scrape").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "markdown": "# Pricing\nPro $10 per user/month",
                    "metadata": {
                        "title": "Pricing",
                        "sourceURL": "https://acme.example/pricing",
                        "statusCode": 200,
                    },
                },
            },
        )
    )
    cache = FakeCache()
    ctx = ToolContext(cache=cache)
    tool = FetchPageTool(settings)

    result = await tool.run(
        ctx, FetchPageInput(url="https://acme.example/pricing", render_js=True)
    )

    assert result.ok and result.data is not None
    page = result.data
    assert page.title == "Pricing"
    assert page.final_url == "https://acme.example/pricing"
    assert "Pro $10" in page.markdown
    assert len(page.content_hash) == 64
    assert page.status == 200
    sent = json.loads(route.calls[0].request.content)
    assert sent["url"] == "https://acme.example/pricing"
    assert sent["waitFor"] == 2000  # render_js=true
    assert route.calls[0].request.headers["authorization"] == "Bearer firecrawl-test"

    # 缓存命中保留原始 fetched_at
    cached = await tool.run(
        ctx, FetchPageInput(url="https://acme.example/pricing", render_js=True)
    )
    assert cached.cached is True
    assert cached.data is not None and cached.data.fetched_at == page.fetched_at
    assert route.call_count == 1


async def test_fetch_page_blocks_ssrf_before_any_http(settings: Settings) -> None:
    result = await FetchPageTool(settings).run(
        ToolContext(), FetchPageInput(url="http://127.0.0.1:8080/")
    )
    assert result.ok is False
    assert result.error is not None
    assert result.error.code == "SSRF_BLOCKED"
    assert result.error.retryable is False


@respx.mock
async def test_fetch_page_rejects_redirect_to_private_address(
    settings: Settings, public_dns
) -> None:
    respx.post("https://api.firecrawl.dev/v2/scrape").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "markdown": "content",
                    "metadata": {"sourceURL": "http://127.0.0.1/admin", "statusCode": 200},
                },
            },
        )
    )
    result = await FetchPageTool(settings).run(
        ToolContext(), FetchPageInput(url="https://acme.example/")
    )
    assert result.ok is False
    assert result.error is not None and result.error.code == "SSRF_BLOCKED"


@respx.mock
async def test_fetch_page_http_403_maps_to_blocked(
    settings: Settings, public_dns, no_sleep
) -> None:
    route = respx.post("https://api.firecrawl.dev/v2/scrape").mock(
        return_value=httpx.Response(403, json={"error": "blocked"})
    )
    result = await FetchPageTool(settings).run(
        ToolContext(), FetchPageInput(url="https://acme.example/")
    )
    assert result.ok is False
    assert result.error is not None and result.error.code == "BLOCKED"
    assert route.call_count == 1


@respx.mock
async def test_fetch_page_cache_payload_roundtrip(settings: Settings, public_dns) -> None:
    respx.post("https://api.firecrawl.dev/v2/scrape").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "markdown": "hello",
                    "metadata": {"title": "Home", "sourceURL": "https://acme.example/"},
                },
            },
        )
    )
    cache = FakeCache()
    ctx = ToolContext(cache=cache)
    tool = FetchPageTool(settings)
    await tool.run(ctx, FetchPageInput(url="https://acme.example/"))
    entry = next(iter(cache.data.values()))
    # 写入缓存的内容可直接反序列化为 FetchedPage
    restored = SearchWebOutput  # noqa: F841 — 仅确认模块导入
    from app.tools.fetch_page import FetchedPage

    page = FetchedPage.model_validate(entry.payload)
    assert page.markdown == "hello"
    assert page.fetched_at == entry.fetched_at
