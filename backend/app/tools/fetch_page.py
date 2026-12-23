"""fetch_page 工具：Firecrawl 主路径 → Playwright 兜底（设计文档 §4.3 / §11.2）。"""

from __future__ import annotations

import asyncio
import hashlib
import weakref
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.config import Settings
from app.observability import get_logger
from app.tools._http import ToolCallFailure, http_client, post_json
from app.tools.cache import CacheEntry, build_cache_key
from app.tools.context import ToolContext
from app.tools.registry import ToolDef, ToolResult
from app.tools.ssrf_guard import SSRFError, validate_url

logger = get_logger("app.tools.fetch_page")

FIRECRAWL_SCRAPE_URL = "https://api.firecrawl.dev/v2/scrape"
ADAPTER_VERSION = "v2"
MAX_MARKDOWN_CHARS = 200_000
# 全局 Firecrawl 并发上限（设计 §4.5 全局工具信号量；免费档并发较低，避免 429）
FIRECRAWL_CONCURRENCY = 2
_LOOP_SEMAPHORES: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = weakref.WeakKeyDictionary()


def _firecrawl_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = _LOOP_SEMAPHORES.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(FIRECRAWL_CONCURRENCY)
        _LOOP_SEMAPHORES[loop] = sem
    return sem


class FetchPageInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1, max_length=2048, description="要抓取的 http/https URL")
    render_js: bool = Field(default=False, description="是否需要渲染 JavaScript")


class FetchedPage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str
    final_url: str
    status: int
    title: str | None = None
    markdown: str = ""
    content_hash: str = ""
    fetched_at: datetime
    truncated: bool = False


class FetchPageTool(ToolDef[FetchPageInput, FetchedPage]):
    def __init__(self, settings: Settings) -> None:
        super().__init__(
            name="fetch_page",
            description="抓取一个公开网页并返回正文 Markdown、标题与最终 URL。仅支持公开可访问页面。",
            input_model=FetchPageInput,
            output_model=FetchedPage,
            timeout_s=30,
            max_retries=3,
            cache_ttl_s=settings.source_cache_ttl_h * 3600,
            is_read_only=True,
            cost_hint_usd=0.01,
        )
        self._api_key = settings.firecrawl_api_key
        self._cache_ttl_s = settings.source_cache_ttl_h * 3600

    async def run(self, ctx: ToolContext, params: FetchPageInput) -> ToolResult[FetchedPage]:
        stop = ctx.stop_reason()
        if stop is not None:
            return ToolResult.failure(stop, "工具调用被取消或超时")  # type: ignore[arg-type]

        try:
            await validate_url(params.url)
        except SSRFError as exc:
            return ToolResult.failure("SSRF_BLOCKED", str(exc))

        normalized: dict[str, Any] = {"url": params.url, "render_js": params.render_js}
        cache_key = build_cache_key(self.name, normalized, ADAPTER_VERSION)

        if ctx.cache is not None and not ctx.force_refresh:
            entry: CacheEntry | None = await ctx.cache.get(cache_key)
            if entry is not None:
                try:
                    page = FetchedPage.model_validate(entry.payload)
                    return ToolResult.success(page, cached=True)
                except Exception:  # noqa: BLE001 — 缓存损坏则回源
                    logger.warning("fetch_cache_invalid", cache_key=cache_key[:12])

        if self._api_key:
            result = await self._fetch_firecrawl(ctx, params)
        else:
            result = await self._fetch_playwright(ctx, params)

        if result.ok and not result.cached:
            result = result.model_copy(update={"cost_usd": self.cost_hint_usd})
        if result.ok and result.data is not None and ctx.cache is not None:
            await ctx.cache.set(
                cache_key=cache_key,
                tool_name=self.name,
                payload=result.data.model_dump(mode="json"),
                status="ok" if result.data.markdown.strip() else "no_data",
                fetched_at=result.data.fetched_at,
                ttl_s=self._cache_ttl_s,
                adapter_version=ADAPTER_VERSION,
            )
        return result

    async def _fetch_firecrawl(
        self, ctx: ToolContext, params: FetchPageInput
    ) -> ToolResult[FetchedPage]:
        body: dict[str, Any] = {
            "url": params.url,
            "formats": ["markdown"],
            "onlyMainContent": True,
        }
        if params.render_js:
            body["waitFor"] = 2000
        try:
            async with _firecrawl_semaphore(), http_client(ctx) as client:
                payload = await post_json(
                    client,
                    FIRECRAWL_SCRAPE_URL,
                    ctx=ctx,
                    json=body,
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    timeout_s=self.timeout_s,
                    max_attempts=self.max_retries,
                )
        except ToolCallFailure as exc:
            return ToolResult.failure(exc.code, exc.message)  # type: ignore[arg-type]

        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        markdown = data.get("markdown")
        if markdown is None:
            markdown = data.get("content")
        if not isinstance(markdown, str):
            return ToolResult.failure("PARSE_FAILED", "Firecrawl 响应缺少 markdown")

        final_url = str(metadata.get("sourceURL") or metadata.get("url") or params.url)
        try:
            await validate_url(final_url)
        except SSRFError as exc:
            return ToolResult.failure("SSRF_BLOCKED", f"重定向目标不安全: {exc}")

        try:
            status = int(metadata.get("statusCode") or 200)
        except (TypeError, ValueError):
            status = 200
        if status >= 400:
            return ToolResult.failure("SOURCE_UNAVAILABLE", f"页面返回 HTTP {status}")

        truncated = len(markdown) > MAX_MARKDOWN_CHARS
        if truncated:
            markdown = markdown[:MAX_MARKDOWN_CHARS]
        title = metadata.get("title")
        page = FetchedPage(
            url=params.url,
            final_url=final_url,
            status=status,
            title=str(title) if title else None,
            markdown=markdown,
            content_hash=hashlib.sha256(markdown.encode("utf-8")).hexdigest(),
            fetched_at=datetime.now(timezone.utc),
            truncated=truncated,
        )
        return ToolResult.success(page)

    async def _fetch_playwright(
        self, ctx: ToolContext, params: FetchPageInput
    ) -> ToolResult[FetchedPage]:
        """兜底方案：本机未安装 Playwright 时返回 SOURCE_UNAVAILABLE。"""
        try:
            from playwright.async_api import async_playwright  # type: ignore[import-not-found]
        except ImportError:
            return ToolResult.failure(
                "SOURCE_UNAVAILABLE", "未配置 FIRECRAWL_API_KEY 且未安装 Playwright"
            )
        # Playwright 兜底实现留待需要时补齐（M1 使用 Firecrawl 主路径）
        _ = async_playwright
        return ToolResult.failure("SOURCE_UNAVAILABLE", "Playwright 兜底抓取尚未启用")
