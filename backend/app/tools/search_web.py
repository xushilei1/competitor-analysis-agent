"""search_web 工具（Tavily）：设计文档 §4.3。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.config import Settings
from app.observability import get_logger
from app.tools._http import ToolCallFailure, http_client, post_json
from app.tools.cache import CacheEntry, build_cache_key
from app.tools.context import ToolContext
from app.tools.registry import ToolDef, ToolResult

logger = get_logger("app.tools.search_web")

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
ADAPTER_VERSION = "v1"


class SearchWebInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=200, description="搜索关键词")
    max_results: int = Field(default=5, ge=1, le=10, description="返回结果数量 1–10")
    include_domains: list[str] | None = Field(
        default=None, description="仅在这些域名内搜索，例如 ['notion.so']"
    )


class SearchHit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = ""
    url: str
    snippet: str = ""
    rank: int = 0
    published_at: str | None = None


class SearchWebOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hits: list[SearchHit]


class SearchWebTool(ToolDef[SearchWebInput, SearchWebOutput]):
    def __init__(self, settings: Settings) -> None:
        super().__init__(
            name="search_web",
            description=(
                "搜索公开网页，返回标题、URL 与摘要片段。用于查找产品官网、定价页、评论与讨论页面。"
            ),
            input_model=SearchWebInput,
            output_model=SearchWebOutput,
            timeout_s=15,
            max_retries=2,
            cache_ttl_s=settings.source_cache_ttl_h * 3600,
            is_read_only=True,
            cost_hint_usd=0.01,
        )
        self._api_key = settings.tavily_api_key
        self._cache_ttl_s = settings.source_cache_ttl_h * 3600

    async def run(self, ctx: ToolContext, params: SearchWebInput) -> ToolResult[SearchWebOutput]:
        stop = ctx.stop_reason()
        if stop is not None:
            return ToolResult.failure(stop, "工具调用被取消或超时")  # type: ignore[arg-type]

        normalized: dict[str, Any] = {
            "query": params.query.strip(),
            "max_results": params.max_results,
            "include_domains": sorted(params.include_domains or []),
        }
        cache_key = build_cache_key(self.name, normalized, ADAPTER_VERSION)

        if ctx.cache is not None and not ctx.force_refresh:
            entry: CacheEntry | None = await ctx.cache.get(cache_key)
            if entry is not None:
                try:
                    output = SearchWebOutput.model_validate(entry.payload)
                    return ToolResult.success(output, cached=True)
                except Exception:  # noqa: BLE001 — 缓存损坏则回源
                    logger.warning("search_cache_invalid", cache_key=cache_key[:12])

        if not self._api_key:
            return ToolResult.failure("SOURCE_UNAVAILABLE", "未配置 TAVILY_API_KEY")

        body: dict[str, Any] = {
            "api_key": self._api_key,
            "query": normalized["query"],
            "max_results": normalized["max_results"],
            "search_depth": "basic",
        }
        if normalized["include_domains"]:
            body["include_domains"] = normalized["include_domains"]

        try:
            async with http_client(ctx) as client:
                payload = await post_json(
                    client,
                    TAVILY_SEARCH_URL,
                    ctx=ctx,
                    json=body,
                    timeout_s=self.timeout_s,
                    max_attempts=self.max_retries + 1,
                )
        except ToolCallFailure as exc:
            return ToolResult.failure(exc.code, exc.message)  # type: ignore[arg-type]

        raw_results = payload.get("results")
        if not isinstance(raw_results, list):
            return ToolResult.failure("PARSE_FAILED", "Tavily 响应缺少 results")

        hits: list[SearchHit] = []
        for rank, item in enumerate(raw_results, start=1):
            if not isinstance(item, dict):
                continue
            url = item.get("url")
            if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                continue
            hits.append(
                SearchHit(
                    title=str(item.get("title") or ""),
                    url=url,
                    snippet=str(item.get("content") or item.get("snippet") or "")[:1000],
                    rank=rank,
                    published_at=(
                        str(item.get("published_date"))
                        if item.get("published_date") is not None
                        else None
                    ),
                )
            )

        output = SearchWebOutput(hits=hits)
        if ctx.cache is not None:
            await ctx.cache.set(
                cache_key=cache_key,
                tool_name=self.name,
                payload=output.model_dump(mode="json"),
                status="ok" if hits else "no_data",
                fetched_at=datetime.now(timezone.utc),
                ttl_s=self._cache_ttl_s,
                adapter_version=ADAPTER_VERSION,
            )
        return ToolResult.success(output, cost_usd=self.cost_hint_usd)
