"""fetch_reviews 工具：评论平台公开页面 / 公开接口（设计文档 §4.3 / §11.2）。

支持平台：g2 / capterra / trustpilot / producthunt（site: 搜索 + 抓取公开页）、
app_store（iTunes Search API + 评论 RSS，均无需密钥）。
每个平台独立状态：ok | partial | unavailable | no_data。
"""

from __future__ import annotations

import asyncio
import re
import weakref
from datetime import datetime, timezone
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from app.config import Settings
from app.observability import get_logger
from app.tools._http import ToolCallFailure, get_json, http_client
from app.tools.cache import CacheEntry, build_cache_key
from app.tools.context import ToolContext
from app.tools.cost_policy import is_degraded
from app.tools.fetch_page import FetchPageInput, FetchPageTool
from app.tools.registry import ToolDef, ToolResult
from app.tools.search_web import SearchWebInput, SearchWebTool

logger = get_logger("app.tools.fetch_reviews")

ADAPTER_VERSION = "v6"
SUPPORTED_PLATFORMS = ("g2", "capterra", "trustpilot", "producthunt", "app_store")
PLATFORM_DOMAINS = {
    "g2": "g2.com",
    "capterra": "capterra.com",
    "trustpilot": "trustpilot.com",
    "producthunt": "producthunt.com",
}
MAX_MARKDOWN_CHARS = 30_000
ITUNES_SEARCH_URL = "https://itunes.apple.com/search"
ITUNES_RSS_URL = "https://itunes.apple.com/rss/customerreviews/id={track_id}/sortBy=mostRecent/json"

# 每平台并发上限（设计 §4.5 平台级信号量；按事件循环惰性创建）
PLATFORM_CONCURRENCY = 2
_LOOP_PLATFORM_SEMAPHORES: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Semaphore]]" = weakref.WeakKeyDictionary()


def _platform_semaphore(platform: str) -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    bucket = _LOOP_PLATFORM_SEMAPHORES.get(loop)
    if bucket is None:
        bucket = {}
        _LOOP_PLATFORM_SEMAPHORES[loop] = bucket
    sem = bucket.get(platform)
    if sem is None:
        sem = asyncio.Semaphore(PLATFORM_CONCURRENCY)
        bucket[platform] = sem
    return sem


def _slug_tokens(name: str) -> list[str]:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return [token for token in slug.split("-") if len(token) >= 3]


_DOMAIN_SUFFIX_RE = re.compile(r"\.(com|io|ai|app|co|net|org|so|dev|cn|uk|us)$", re.IGNORECASE)
_POSSESSIVE_RE = re.compile(r"['’]s\b", re.IGNORECASE)


def _product_slug_key(product_name: str, website: str | None = None) -> str:
    """产品名归一化为 slug 前缀键（去掉所有格与 .com 等域名后缀）；无 ASCII 名称时退回官网标识。"""
    text = _POSSESSIVE_RE.sub("", product_name.strip())
    text = _DOMAIN_SUFFIX_RE.sub("", text)
    key = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    if key:
        return key
    label = _website_label(website)
    if not label:
        return ""
    return re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")


def _segment_matches_product(slug_segment: str, key: str) -> bool:
    """slug 段必须以前缀方式完整匹配归一化产品名，避免通用词（ultimate/hand 等）误命中其他产品。"""
    if not key:
        return False
    segment = re.sub(r"[^a-z0-9]+", "-", slug_segment.lower()).strip("-")
    return (
        segment == key
        or segment.startswith(key + "-")
        or segment.startswith(key + "_")
    )


def _segment_after(path: str, marker: str) -> str | None:
    index = path.find(marker)
    if index < 0:
        return None
    rest = path[index + len(marker):]
    segment = rest.split("/", 1)[0]
    return segment or None


_NOISE_SUBPATHS = ("/competitors", "/alternatives", "/compare", "/vs/", "/integrations", "/reviews-of")


def _website_label(website: str | None) -> str | None:
    if not website:
        return None
    try:
        host = (urlsplit(website).hostname or "").lower()
    except ValueError:
        return None
    if host.startswith("www."):
        host = host[4:]
    label = host.split(".", 1)[0]
    return label if len(label) >= 3 else None


def url_matches_platform(
    platform: str, url: str, product_name: str, website: str | None = None
) -> bool:
    """过滤明显不是该产品评论页的命中（分类页、对比文章、其他产品/插件页等）。"""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    path = (parts.path or "").lower()
    tokens = _slug_tokens(product_name)
    key = _product_slug_key(product_name, website)

    if platform == "g2":
        if not (host == "g2.com" or host.endswith(".g2.com")):
            return False
        if host.startswith("learn.") or host.startswith("ai."):
            # 知识库/对比文章/AI 生成页通常不是该产品的官方评论页
            return False
        if any(noise in path for noise in _NOISE_SUBPATHS):
            return False
        segment = None
        for marker in ("/products/", "/product/"):
            segment = _segment_after(path, marker)
            if segment:
                break
        if not segment:
            return False
        return _segment_matches_product(segment, key)
    if platform == "capterra":
        if not (host == "capterra.com" or host.endswith(".capterra.com")):
            return False
        if any(noise in path for noise in _NOISE_SUBPATHS):
            return False
        segment = None
        if "/p/" in path:
            # /p/<id>/<slug>/... 的形式，取 id 后一段；否则在整段中找产品匹配
            rest = path.split("/p/", 1)[1]
            parts_after = [p for p in rest.split("/") if p]
            if len(parts_after) >= 2:
                segment = parts_after[1]
            elif parts_after:
                segment = parts_after[0]
        elif "/products/" in path:
            segment = _segment_after(path, "/products/")
        else:
            return False
        if not segment:
            return False
        return _segment_matches_product(segment, key)
    if platform == "trustpilot":
        if not (host == "trustpilot.com" or host.endswith(".trustpilot.com")):
            return False
        segment = _segment_after(path, "/review/")
        if not segment:
            return False
        # /review/<domain>：域名需匹配产品名（notion.so）或产品官网主域（atlassian.com）
        candidates = list(tokens)
        website_label = _website_label(website)
        if website_label:
            candidates.append(website_label)
        return any(
            segment == token
            or segment.startswith(token + ".")
            or segment.startswith(token + "-")
            for token in candidates
        )
    if platform == "producthunt":
        if not (host == "producthunt.com" or host.endswith(".producthunt.com")):
            return False
        if any(noise in path for noise in _NOISE_SUBPATHS):
            return False
        segment = _segment_after(path, "/products/")
        if not segment:
            return False
        return _segment_matches_product(segment, key)
    return False


_RATING_RE = re.compile(r"(\d(?:\.\d)?)\s*(?:out of\s*5|/\s*5|stars?\b)", re.IGNORECASE)
_CJK_RUN_RE = re.compile(r"[㐀-䶿一-鿿豈-﫿]{2,}")
_APP_STOPWORDS = frozenset({"the", "for", "and", "app", "apps", "mobile", "software", "inc", "ltd", "llc", "com"})


def app_matches_product(
    app: dict[str, Any], product_name: str, website: str | None = None
) -> bool:
    """iTunes 搜索结果必须与产品名或官网标识匹配，避免采信无关应用。"""
    name_text = " ".join(
        str(app.get(key) or "")
        for key in ("trackName", "trackCensoredName", "trackViewUrl")
    )
    app_tokens = set(re.findall(r"[a-z0-9]+", name_text.lower()))
    tokens = [t for t in _slug_tokens(product_name) if t not in _APP_STOPWORDS]
    label = _website_label(website)
    anchors = ([tokens[0]] if tokens else []) + ([label] if label else [])
    if anchors:
        return any(anchor in app_tokens for anchor in anchors)
    # 纯中文产品名（无 ASCII token、无官网标识）：要求中文品牌片段出现在应用名中
    return any(fragment in name_text for fragment in _CJK_RUN_RE.findall(product_name))

_COUNT_RE = re.compile(r"([\d,]{2,})\s*(?:reviews|ratings|global ratings)", re.IGNORECASE)


class ReviewSample(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rating: float | None = None
    title: str = ""
    excerpt: str = ""
    date: str | None = None
    url: str | None = None


class ReviewCollection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    platform: str
    status: Literal["ok", "partial", "unavailable", "no_data"]
    url: str | None = None
    title: str | None = None
    rating: float | None = None
    review_count: int | None = None
    samples: list[ReviewSample] = Field(default_factory=list)
    markdown: str = ""
    fetched_at: datetime
    error_code: str | None = None


class FetchReviewsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_name: str = Field(min_length=1, max_length=120, description="产品名称")
    website: str | None = Field(default=None, max_length=2048, description="产品官网（可选）")
    platforms: list[str] | None = Field(
        default=None, description="要查询的平台，默认全部可用平台"
    )


class FetchReviewsOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    collections: list[ReviewCollection]


def parse_rating_and_count(markdown: str) -> tuple[float | None, int | None]:
    rating: float | None = None
    match = _RATING_RE.search(markdown)
    if match:
        try:
            value = float(match.group(1))
            if 0 <= value <= 5:
                rating = value
        except ValueError:
            pass
    count: int | None = None
    for count_match in _COUNT_RE.finditer(markdown):
        try:
            candidate = int(count_match.group(1).replace(",", ""))
        except ValueError:
            continue
        if candidate > 0 and (count is None or candidate > count):
            count = candidate
    return rating, count


class FetchReviewsTool(ToolDef[FetchReviewsInput, FetchReviewsOutput]):
    def __init__(self, settings: Settings) -> None:
        super().__init__(
            name="fetch_reviews",
            description=(
                "查询产品在公开评论平台（G2、Capterra、Trustpilot、Product Hunt、App Store）"
                "上的评分、评论数量与评论内容摘要。每个平台独立返回状态。"
            ),
            input_model=FetchReviewsInput,
            output_model=FetchReviewsOutput,
            timeout_s=45,
            max_retries=3,
            cache_ttl_s=settings.source_cache_ttl_h * 3600,
            is_read_only=True,
            cost_hint_usd=0.02,
        )
        self._search = SearchWebTool(settings)
        self._fetch = FetchPageTool(settings)
        self._cache_ttl_s = settings.source_cache_ttl_h * 3600

    async def run(
        self, ctx: ToolContext, params: FetchReviewsInput
    ) -> ToolResult[FetchReviewsOutput]:
        stop = ctx.stop_reason()
        if stop is not None:
            return ToolResult.failure(stop, "工具调用被取消或超时")  # type: ignore[arg-type]

        platforms = params.platforms or list(SUPPORTED_PLATFORMS)
        platforms = [p for p in platforms if p in SUPPORTED_PLATFORMS] or list(SUPPORTED_PLATFORMS)
        if is_degraded(ctx.budget):
            # 成本护栏 ≥70%：样本量减半（平台数减半），降级不静默（日志 + coverage 缺口）
            platforms = platforms[: max(1, len(platforms) // 2)]
            logger.warning("reviews_degraded_by_budget", platforms=platforms)
        normalized = {"product_name": params.product_name.strip(), "platforms": sorted(platforms)}
        cache_key = build_cache_key(self.name, normalized, ADAPTER_VERSION)

        if ctx.cache is not None and not ctx.force_refresh:
            entry: CacheEntry | None = await ctx.cache.get(cache_key)
            if entry is not None:
                try:
                    return ToolResult.success(
                        FetchReviewsOutput.model_validate(entry.payload), cached=True
                    )
                except Exception:  # noqa: BLE001
                    logger.warning("reviews_cache_invalid", cache_key=cache_key[:12])

        collections: list[ReviewCollection] = []
        for platform in platforms:
            if ctx.stop_reason() is not None:
                collections.append(self._unavailable(platform, "CANCELLED"))
                continue
            async with _platform_semaphore(platform):
                collections.append(await self._collect_platform(ctx, platform, params))

        output = FetchReviewsOutput(collections=collections)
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

    async def _collect_platform(
        self, ctx: ToolContext, platform: str, params: FetchReviewsInput
    ) -> ReviewCollection:
        if platform == "app_store":
            return await self._collect_app_store(ctx, params.product_name, params.website)
        return await self._collect_search_platform(
            ctx, platform, params.product_name, params.website
        )

    async def _try_direct_g2(
        self, ctx: ToolContext, product_name: str
    ) -> ReviewCollection | None:
        """G2 直接按产品 slug 访问 `/products/<slug>/reviews`（Tavily 对 G2 的召回噪声大）。"""
        now = datetime.now(timezone.utc)
        slug = re.sub(r"[^a-z0-9]+", "-", product_name.lower()).strip("-")
        if not slug:
            return None
        url = f"https://www.g2.com/products/{slug}/reviews"
        page = await self._fetch.run(ctx, FetchPageInput(url=url, render_js=False))
        if not page.ok or page.data is None:
            return None
        markdown = page.data.markdown[:MAX_MARKDOWN_CHARS]
        lowered = markdown.lower()
        if not markdown.strip():
            return None
        delisted_markers = ("is no longer valid", "no longer listed", "has been removed")
        if any(marker in lowered[:600] for marker in delisted_markers):
            # G2 明确提示该产品已下架：不应回退搜索去误抓同名/其他产品
            return ReviewCollection(platform="g2", status="no_data", url=url, fetched_at=now)
        rating, count = parse_rating_and_count(markdown)
        has_signals = rating is not None or count is not None or "review" in lowered
        return ReviewCollection(
            platform="g2",
            status="ok" if has_signals else "partial",
            url=url,
            title=page.data.title,
            rating=rating,
            review_count=count,
            markdown=markdown,
            fetched_at=page.data.fetched_at,
        )

    async def _collect_search_platform(
        self,
        ctx: ToolContext,
        platform: str,
        product_name: str,
        website: str | None = None,
    ) -> ReviewCollection:
        domain = PLATFORM_DOMAINS[platform]
        now = datetime.now(timezone.utc)
        if platform == "g2":
            direct = await self._try_direct_g2(ctx, product_name)
            if direct is not None:
                return direct
        # 先尝试更精准的路径限定查询，无有效命中时再用域名限定查询兜底
        queries = [
            f"site:{domain}/{'p' if platform == 'capterra' else ('review' if platform == 'trustpilot' else ('products' if platform in ('g2', 'producthunt') else 'p'))} "
            f"{product_name} reviews",
            f"site:{domain} {product_name} reviews",
        ]
        hits: list[Any] = []
        search_error: str | None = None
        for query in queries:
            search = await self._search.run(
                ctx, SearchWebInput(query=query[:200], max_results=5)
            )
            if not search.ok or search.data is None:
                search_error = search.error.code if search.error else "SOURCE_UNAVAILABLE"
                continue
            hits = list(search.data.hits)
            if any(url_matches_platform(platform, h.url, product_name, website) for h in hits):
                break
        if not hits and search_error is not None:
            return self._unavailable(platform, search_error)
        valid_hits = [
            h for h in hits if url_matches_platform(platform, h.url, product_name, website)
        ]
        if valid_hits:
            # 优先选择明确的评论页（含 /reviews 或 /review/），其次才是产品讨论/概览页
            hit = min(
                valid_hits,
                key=lambda h: 0 if ("/reviews" in h.url.lower() or "/review/" in h.url.lower()) else 1,
            )
        else:
            hit = None
        if hit is None:
            # 找不到属于该产品的评论页时不使用分类/对比/其他产品页，避免污染口碑数据
            return ReviewCollection(platform=platform, status="no_data", fetched_at=now)

        page = await self._fetch.run(ctx, FetchPageInput(url=hit.url, render_js=False))
        if not page.ok or page.data is None:
            error_code = page.error.code if page.error else "SOURCE_UNAVAILABLE"
            return ReviewCollection(
                platform=platform,
                status="unavailable",
                url=hit.url,
                title=hit.title or None,
                fetched_at=now,
                error_code=error_code,
            )
        markdown = page.data.markdown[:MAX_MARKDOWN_CHARS]
        if not markdown.strip():
            return ReviewCollection(
                platform=platform,
                status="no_data",
                url=hit.url,
                title=page.data.title,
                fetched_at=page.data.fetched_at,
            )
        rating, count = parse_rating_and_count(markdown)
        has_review_signals = rating is not None or count is not None or "review" in markdown.lower()
        return ReviewCollection(
            platform=platform,
            status="ok" if has_review_signals else "partial",
            url=hit.url,
            title=page.data.title,
            rating=rating,
            review_count=count,
            markdown=markdown,
            fetched_at=page.data.fetched_at,
        )

    async def _collect_app_store(
        self, ctx: ToolContext, product_name: str, website: str | None = None
    ) -> ReviewCollection:
        now = datetime.now(timezone.utc)
        try:
            async with http_client(ctx) as client:
                search_payload: Any = await get_json(
                    client,
                    ITUNES_SEARCH_URL,
                    ctx=ctx,
                    params={"term": product_name, "entity": "software", "limit": 5},
                    timeout_s=self.timeout_s,
                    max_attempts=2,
                )
        except ToolCallFailure as exc:
            return self._unavailable("app_store", exc.code)

        results = search_payload.get("results") if isinstance(search_payload, dict) else None
        if not results:
            return ReviewCollection(platform="app_store", status="no_data", fetched_at=now)
        app = next(
            (
                item
                for item in results
                if isinstance(item, dict)
                and app_matches_product(item, product_name, website)
            ),
            None,
        )
        if app is None:
            # iTunes 模糊搜索会返回同名/无关应用（如搜护手霜返回健康类 App），不相关则不采信
            logger.info(
                "app_store_no_relevant_result",
                product_name=product_name,
                result_titles=[str(i.get("trackName") or "") for i in results if isinstance(i, dict)],
            )
            return ReviewCollection(platform="app_store", status="no_data", fetched_at=now)
        track_id = app.get("trackId")
        title = str(app.get("trackName") or "")
        url = str(app.get("trackViewUrl") or "") or None
        rating = app.get("averageUserRating")
        count = app.get("userRatingCount")
        lines = [f"# {title} (App Store)"]
        if rating is not None:
            lines.append(f"Average rating: {rating} out of 5")
        if count is not None:
            lines.append(f"{count} ratings")

        samples: list[ReviewSample] = []
        if track_id is not None:
            try:
                async with http_client(ctx) as client:
                    rss_payload: Any = await get_json(
                        client,
                        ITUNES_RSS_URL.format(track_id=track_id),
                        ctx=ctx,
                        timeout_s=self.timeout_s,
                        max_attempts=2,
                    )
                feed = rss_payload.get("feed") if isinstance(rss_payload, dict) else None
                entries = feed.get("entry") if isinstance(feed, dict) else None
                if isinstance(entries, dict):
                    entries = [entries]
                for entry in (entries or [])[1:6]:
                    if not isinstance(entry, dict):
                        continue
                    sample_rating = entry.get("im:rating", {}).get("label")
                    sample_title = entry.get("title", {}).get("label", "")
                    sample_content = entry.get("content", {}).get("label", "")
                    sample_link = entry.get("link", {}).get("attributes", {}).get("href")
                    samples.append(
                        ReviewSample(
                            rating=float(sample_rating) if sample_rating else None,
                            title=str(sample_title),
                            excerpt=str(sample_content)[:500],
                            url=sample_link,
                        )
                    )
                    lines.append(f"- [{sample_rating}/5] {sample_title}: {str(sample_content)[:300]}")
            except ToolCallFailure:
                pass  # 评论 RSS 失败不影响评分与数量

        return ReviewCollection(
            platform="app_store",
            status="ok",
            url=url,
            title=title or None,
            rating=float(rating) if rating is not None else None,
            review_count=int(count) if count is not None else None,
            samples=samples,
            markdown="\n".join(lines)[:MAX_MARKDOWN_CHARS],
            fetched_at=now,
        )

    @staticmethod
    def _unavailable(platform: str, error_code: str) -> ReviewCollection:
        return ReviewCollection(
            platform=platform,
            status="unavailable",
            fetched_at=datetime.now(timezone.utc),
            error_code=error_code,
        )
