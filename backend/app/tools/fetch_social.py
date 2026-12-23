"""fetch_social 工具：Reddit 公开页 + X API v2（设计文档 §4.3 / §11.2）。

- Reddit：site:reddit.com 搜索 + 抓取公开讨论页；
- X：需 X_BEARER_TOKEN；未配置时该平台直接 unavailable（不发起请求）。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.config import Settings
from app.observability import get_logger
import httpx

from app.tools._http import ToolCallFailure, get_json, http_client
from app.tools.cache import CacheEntry, build_cache_key
from app.tools.context import ToolContext
from app.tools.cost_policy import is_degraded
from app.tools.fetch_page import FetchPageInput, FetchPageTool
from app.tools.registry import ToolDef, ToolResult
from app.tools.search_web import SearchWebInput, SearchWebTool

logger = get_logger("app.tools.fetch_social")

ADAPTER_VERSION = "v1"
NL = chr(10)
SUPPORTED_PLATFORMS = ("reddit", "x")
MAX_MARKDOWN_CHARS = 30_000
X_RECENT_SEARCH_URL = "https://api.x.com/2/tweets/search/recent"
REDDIT_TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
REDDIT_SEARCH_URL = "https://oauth.reddit.com/search"


class SocialThread(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = ""
    excerpt: str = ""
    url: str | None = None
    date: str | None = None
    score: float | None = None


class SocialCollection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    platform: str
    status: Literal["ok", "partial", "unavailable", "no_data"]
    url: str | None = None
    title: str | None = None
    mention_level: Literal["high", "medium", "low", "unknown"] = "unknown"
    threads: list[SocialThread] = Field(default_factory=list)
    markdown: str = ""
    fetched_at: datetime
    error_code: str | None = None


class FetchSocialInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_name: str = Field(min_length=1, max_length=120, description="产品名称")
    aliases: list[str] = Field(default_factory=list, description="产品别名/曾用名")
    platforms: list[str] | None = Field(
        default=None, description="要查询的平台，默认 ['reddit', 'x']"
    )


class FetchSocialOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    collections: list[SocialCollection]


def mention_level_from_count(count: int) -> Literal["high", "medium", "low", "unknown"]:
    if count >= 4:
        return "high"
    if count >= 2:
        return "medium"
    if count == 1:
        return "low"
    return "unknown"


class FetchSocialTool(ToolDef[FetchSocialInput, FetchSocialOutput]):
    def __init__(self, settings: Settings) -> None:
        super().__init__(
            name="fetch_social",
            description=(
                "查询产品在社交媒体（Reddit、X）上的公开讨论：讨论量级、主要话题与典型观点。"
                "每个平台独立返回状态；未配置 X API 凭证时 X 平台返回 unavailable。"
            ),
            input_model=FetchSocialInput,
            output_model=FetchSocialOutput,
            timeout_s=45,
            max_retries=3,
            cache_ttl_s=settings.source_cache_ttl_h * 3600,
            is_read_only=True,
            cost_hint_usd=0.02,
        )
        self._search = SearchWebTool(settings)
        self._fetch = FetchPageTool(settings)
        self._x_token = settings.x_bearer_token.strip()
        self._reddit_client_id = settings.reddit_client_id.strip()
        self._reddit_client_secret = settings.reddit_client_secret.strip()
        self._user_agent = "competitor-agent/0.1 (competitor analysis demo)"
        self._cache_ttl_s = settings.source_cache_ttl_h * 3600

    async def run(
        self, ctx: ToolContext, params: FetchSocialInput
    ) -> ToolResult[FetchSocialOutput]:
        stop = ctx.stop_reason()
        if stop is not None:
            return ToolResult.failure(stop, "工具调用被取消或超时")  # type: ignore[arg-type]

        platforms = params.platforms or list(SUPPORTED_PLATFORMS)
        platforms = [p for p in platforms if p in SUPPORTED_PLATFORMS] or list(SUPPORTED_PLATFORMS)
        if is_degraded(ctx.budget):
            platforms = platforms[: max(1, len(platforms) // 2)]
            logger.warning("social_degraded_by_budget", platforms=platforms)
        normalized = {
            "product_name": params.product_name.strip(),
            "aliases": sorted(a.strip() for a in params.aliases if a.strip()),
            "platforms": sorted(platforms),
        }
        cache_key = build_cache_key(self.name, normalized, ADAPTER_VERSION)

        if ctx.cache is not None and not ctx.force_refresh:
            entry: CacheEntry | None = await ctx.cache.get(cache_key)
            if entry is not None:
                try:
                    return ToolResult.success(
                        FetchSocialOutput.model_validate(entry.payload), cached=True
                    )
                except Exception:  # noqa: BLE001
                    logger.warning("social_cache_invalid", cache_key=cache_key[:12])

        collections: list[SocialCollection] = []
        for platform in platforms:
            if ctx.stop_reason() is not None:
                collections.append(self._unavailable(platform, "CANCELLED"))
                continue
            if platform == "reddit":
                collections.append(await self._collect_reddit(ctx, params))
            else:
                collections.append(await self._collect_x(ctx, params))

        output = FetchSocialOutput(collections=collections)
        if ctx.cache is not None:
            await ctx.cache.set(
                cache_key=cache_key,
                tool_name=self.name,
                payload=output.model_dump(mode="json"),
                status="ok" if any(c.status == "ok" for c in collections) else "no_data",
                fetched_at=datetime.now(timezone.utc),
                ttl_s=self._cache_ttl_s,
                adapter_version=ADAPTER_VERSION,
            )
        return ToolResult.success(output, cost_usd=self.cost_hint_usd)

    async def _reddit_access_token(self, ctx: ToolContext) -> str:
        """Reddit OAuth2 client_credentials 令牌（https://www.reddit.com/prefs/apps）。"""
        try:
            async with http_client(ctx) as client:
                response = await client.post(
                    REDDIT_TOKEN_URL,
                    auth=(self._reddit_client_id, self._reddit_client_secret),
                    data={"grant_type": "client_credentials"},
                    headers={"User-Agent": self._user_agent},
                    timeout=httpx.Timeout(self.timeout_s, connect=10.0),
                )
        except httpx.HTTPError as exc:
            raise ToolCallFailure("SOURCE_UNAVAILABLE", f"Reddit 令牌请求失败: {type(exc).__name__}") from exc
        if response.status_code in (401, 403):
            raise ToolCallFailure("BLOCKED", f"Reddit 令牌被拒绝（HTTP {response.status_code}）")
        if response.status_code != 200:
            raise ToolCallFailure("SOURCE_UNAVAILABLE", f"Reddit 令牌请求失败（HTTP {response.status_code}）")
        try:
            token = response.json().get("access_token")
        except ValueError as exc:
            raise ToolCallFailure("PARSE_FAILED", "Reddit 令牌响应不是 JSON") from exc
        if not token:
            raise ToolCallFailure("BLOCKED", "Reddit 未返回访问令牌")
        return str(token)

    async def _collect_reddit_oauth(
        self, ctx: ToolContext, params: FetchSocialInput
    ) -> SocialCollection:
        """官方 Reddit OAuth API：oauth.reddit.com/search（替代受限的网页抓取）。"""
        now = datetime.now(timezone.utc)
        token = await self._reddit_access_token(ctx)
        query = params.product_name.strip()
        if params.aliases:
            query = f"{query} OR " + " OR ".join(a.strip() for a in params.aliases if a.strip())
        try:
            async with http_client(ctx) as client:
                payload: Any = await get_json(
                    client,
                    REDDIT_SEARCH_URL,
                    ctx=ctx,
                    params={
                        "q": query[:300],
                        "limit": 10,
                        "sort": "relevance",
                        "t": "year",
                        "type": "link",
                    },
                    headers={
                        "Authorization": f"Bearer {token}",
                        "User-Agent": self._user_agent,
                    },
                    timeout_s=self.timeout_s,
                    max_attempts=2,
                )
        except ToolCallFailure as exc:
            raise exc

        children = (
            (payload.get("data") or {}).get("children")
            if isinstance(payload, dict)
            else None
        )
        if not isinstance(children, list) or not children:
            return SocialCollection(platform="reddit", status="no_data", fetched_at=now)

        threads: list[SocialThread] = []
        lines = [f"# Reddit search results for {params.product_name}"]
        for child in children[:10]:
            if not isinstance(child, dict):
                continue
            data = child.get("data") or {}
            if not isinstance(data, dict):
                continue
            title = str(data.get("title") or "")
            selftext = str(data.get("selftext") or "")
            permalink = str(data.get("permalink") or "")
            url = f"https://www.reddit.com{permalink}" if permalink else None
            score = data.get("score")
            subreddit = data.get("subreddit_name_prefixed") or (
                f"r/{data.get('subreddit')}" if data.get("subreddit") else ""
            )
            created = data.get("created_utc")
            created_date = (
                datetime.fromtimestamp(float(created), tz=timezone.utc).isoformat()
                if isinstance(created, (int, float))
                else None
            )
            threads.append(
                SocialThread(
                    title=title[:200],
                    excerpt=(selftext or title)[:300],
                    url=url,
                    date=created_date,
                    score=float(score) if isinstance(score, (int, float)) else None,
                )
            )
            lines.append(
                "## " + subreddit + " · " + title + NL + selftext[:500] + NL
                + f"(score {score}, comments {data.get('num_comments')})"
            )
        if not threads:
            return SocialCollection(platform="reddit", status="no_data", fetched_at=now)
        return SocialCollection(
            platform="reddit",
            status="ok",
            url=threads[0].url,
            title=f"Reddit: {params.product_name}",
            mention_level=mention_level_from_count(len(threads)),
            threads=threads,
            markdown=(NL * 2).join(lines)[:MAX_MARKDOWN_CHARS],
            fetched_at=now,
        )

    async def _collect_reddit(
        self, ctx: ToolContext, params: FetchSocialInput
    ) -> SocialCollection:
        if self._reddit_client_id and self._reddit_client_secret:
            try:
                return await self._collect_reddit_oauth(ctx, params)
            except ToolCallFailure as exc:
                logger.warning("reddit_oauth_failed_fallback_search", code=exc.code)
        now = datetime.now(timezone.utc)
        query = f"site:reddit.com {params.product_name} review OR discussion"[:200]
        search = await self._search.run(ctx, SearchWebInput(query=query, max_results=5))
        if not search.ok or search.data is None:
            return self._unavailable("reddit", search.error.code if search.error else "SOURCE_UNAVAILABLE")
        hits = [h for h in search.data.hits if "reddit.com" in h.url]
        if not hits:
            return SocialCollection(platform="reddit", status="no_data", fetched_at=now)

        threads = [
            SocialThread(title=h.title, excerpt=h.snippet[:300], url=h.url) for h in hits
        ]
        mention_level = mention_level_from_count(len(hits))
        markdown_parts: list[str] = []
        fetched_any = False
        failed = 0
        for hit in hits[:2]:
            page = await self._fetch.run(ctx, FetchPageInput(url=hit.url, render_js=False))
            if page.ok and page.data is not None and page.data.markdown.strip():
                fetched_any = True
                markdown_parts.append(f"## {hit.title or hit.url}\n{page.data.markdown}")
            else:
                failed += 1
        markdown = "\n\n".join(markdown_parts)[:MAX_MARKDOWN_CHARS]
        if not fetched_any:
            return SocialCollection(
                platform="reddit",
                status="unavailable",
                url=hits[0].url,
                title=hits[0].title or None,
                mention_level=mention_level,
                threads=threads,
                fetched_at=now,
                error_code="SOURCE_UNAVAILABLE",
            )
        return SocialCollection(
            platform="reddit",
            status="partial" if failed else "ok",
            url=hits[0].url,
            title=hits[0].title or None,
            mention_level=mention_level,
            threads=threads,
            markdown=markdown,
            fetched_at=now,
        )

    async def _collect_x(self, ctx: ToolContext, params: FetchSocialInput) -> SocialCollection:
        now = datetime.now(timezone.utc)
        if not self._x_token:
            return self._unavailable("x", "NO_TOKEN")
        terms = [f'"{params.product_name}"'] + [f'"{a}"' for a in params.aliases if a.strip()]
        query = f"({' OR '.join(terms)}) -is:retweet lang:en"
        try:
            async with http_client(ctx) as client:
                payload: Any = await get_json(
                    client,
                    X_RECENT_SEARCH_URL,
                    ctx=ctx,
                    params={"query": query[:512], "max_results": 10, "tweet.fields": "public_metrics,created_at"},
                    headers={"Authorization": f"Bearer {self._x_token}"},
                    timeout_s=self.timeout_s,
                    max_attempts=2,
                )
        except ToolCallFailure as exc:
            return self._unavailable("x", exc.code)
        data = payload.get("data") if isinstance(payload, dict) else None
        if not data:
            return SocialCollection(platform="x", status="no_data", fetched_at=now)
        threads: list[SocialThread] = []
        lines = ["# X (Twitter) recent posts"]
        for tweet in data[:10]:
            if not isinstance(tweet, dict):
                continue
            text = str(tweet.get("text", ""))
            metrics = tweet.get("public_metrics") or {}
            score = metrics.get("like_count")
            tweet_id = tweet.get("id")
            url = f"https://x.com/i/web/status/{tweet_id}" if tweet_id else None
            threads.append(
                SocialThread(
                    title=text[:80], excerpt=text[:300], url=url, date=tweet.get("created_at"),
                    score=float(score) if isinstance(score, (int, float)) else None,
                )
            )
            lines.append(f"- {text[:300]}")
        return SocialCollection(
            platform="x",
            status="ok",
            url=threads[0].url if threads else None,
            title="X recent posts",
            mention_level=mention_level_from_count(len(threads)),
            threads=threads,
            markdown="\n".join(lines)[:MAX_MARKDOWN_CHARS],
            fetched_at=now,
        )

    @staticmethod
    def _unavailable(platform: str, error_code: str) -> SocialCollection:
        return SocialCollection(
            platform=platform,
            status="unavailable",
            fetched_at=datetime.now(timezone.utc),
            error_code=error_code,
        )
