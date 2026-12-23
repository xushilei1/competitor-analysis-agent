"""定价页来源适配器（设计文档 §11.2）：站点限定搜索 → 直连 /pricing → fetch_page(render_js=True)。"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

from app.adapters.base import ScopeTarget, SourceDocumentDraft
from app.adapters.official import SNIPPET_MAX_CHARS
from app.tools.context import ToolContext
from app.tools.fetch_page import FetchPageInput
from app.tools.registry import ToolRegistry
from app.tools.search_web import SearchWebInput

_PRICE_SIGNAL_RE = re.compile(
    r"(\$|€|£|¥|USD|EUR|GBP)\s?\d"
    r"|\bper\s+(user|seat|member|month)\b"
    r"|/\s?(mo|month|user|seat)\b"
    r"|\bbilled\s+(annually|yearly|monthly)\b"
    r"|\bcontact\s+sales\b",
    re.IGNORECASE,
)

MAX_CANDIDATE_URLS = 4

# 帮助中心/博客/文档类路径通常不是官方定价页，排序时后置
_NON_PRICING_SEGMENTS = ("help.", "support.", "docs.", "blog.", "/blog", "/help", "/docs", "/article", "/articles", "/kb", "/licensing")
_LOCALE_PREFIXES = ("/es/", "/zh/", "/fr/", "/de/", "/ja/", "/ko/", "/pt/", "/it/", "/ru/", "/nl/", "/pl/")


def _candidate_rank(url: str, domain: str) -> tuple[int, int, int]:
    """越小越优先：根域 > 定价路径 > 非帮助/博客路径。"""
    host = _host(url)
    host_rank = 0 if host == domain else 1
    lowered = url.lower()
    path = urlsplit(url).path.lower()
    pricing_rank = 0 if ("pricing" in lowered or "plans" in lowered) else 1
    noise = any(seg in lowered for seg in _NON_PRICING_SEGMENTS) or path.startswith(_LOCALE_PREFIXES)
    noise_rank = 1 if noise else 0
    return (noise_rank, host_rank, pricing_rank)


def _product_pricing_url(website_url: str | None) -> str | None:
    """若官网 URL 带有产品路径（如 /software/confluence），优先尝试该路径下的 /pricing。"""
    if not website_url:
        return None
    try:
        parts = urlsplit(website_url)
    except ValueError:
        return None
    path = (parts.path or "").rstrip("/")
    if not parts.scheme or not parts.netloc or not path or path == "/":
        return None
    return f"{parts.scheme}://{parts.netloc}{path}/pricing"


def has_price_signals(markdown: str) -> bool:
    return bool(_PRICE_SIGNAL_RE.search(markdown))


def _host(url: str) -> str:
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return ""
    host = host.lower()
    return host[4:] if host.startswith("www.") else host


def _same_site(url: str, domain: str) -> bool:
    host = _host(url)
    return bool(host) and (host == domain or host.endswith("." + domain))


class PricingAdapter:
    source_type = "pricing"

    def __init__(self, registry: ToolRegistry) -> None:
        self._registry = registry

    async def collect(self, ctx: ToolContext, target: ScopeTarget) -> list[SourceDocumentDraft]:
        domain = _host(target.website_url) if target.website_url else ""
        candidates = await self._candidate_urls(ctx, target.name, domain, target.website_url)

        if not candidates:
            return [self._no_data(target)]

        fetch_tool = self._registry.get("fetch_page")
        last_error: tuple[str, str] | None = None
        for url in candidates[:MAX_CANDIDATE_URLS]:
            result = await fetch_tool.run(ctx, FetchPageInput(url=url, render_js=True))
            if result.cost_usd:
                ctx.budget.add(result.cost_usd)
            if not result.ok or result.data is None:
                last_error = (
                    url,
                    result.error.code if result.error else "SOURCE_UNAVAILABLE",
                )
                continue
            page = result.data
            if not page.markdown.strip():
                continue
            status = "ok" if has_price_signals(page.markdown) else "partial"
            return [
                SourceDocumentDraft(
                    scope_key=target.key,
                    source_type="pricing",
                    platform="official",
                    url=url,
                    final_url=page.final_url,
                    title=page.title,
                    snippet=page.markdown[:SNIPPET_MAX_CHARS],
                    content_hash=page.content_hash,
                    fetched_at=page.fetched_at,
                    status=status,
                    truncated=page.truncated,
                    markdown=page.markdown,
                )
            ]

        if last_error is not None:
            url, code = last_error
            return [
                SourceDocumentDraft(
                    scope_key=target.key,
                    source_type="pricing",
                    platform="official",
                    url=url,
                    status="unavailable",
                    error_code=code,
                    fetched_at=datetime.now(timezone.utc),
                )
            ]
        return [self._no_data(target)]

    async def _candidate_urls(
        self, ctx: ToolContext, name: str, domain: str, website_url: str | None = None
    ) -> list[str]:
        search_tool = self._registry.get("search_web")
        urls: list[str] = []

        product_pricing = _product_pricing_url(website_url)
        if product_pricing:
            urls.append(product_pricing)

        if domain:
            # 已知官网域名时，先尝试常见的 /pricing 直连，再用站点限定搜索兜底
            urls.append(f"https://{domain}/pricing")
            result = await search_tool.run(
                ctx,
                SearchWebInput(
                    query=f"{name} pricing",
                    max_results=5,
                    include_domains=[domain],
                ),
            )
            if result.cost_usd:
                ctx.budget.add(result.cost_usd)
            if result.ok and result.data is not None:
                site_hits = [hit.url for hit in result.data.hits if _same_site(hit.url, domain)]
                urls.extend(sorted(site_hits, key=lambda url: _candidate_rank(url, domain)))

        if not urls:
            result = await search_tool.run(
                ctx, SearchWebInput(query=f"{name} pricing", max_results=5)
            )
            if result.cost_usd:
                ctx.budget.add(result.cost_usd)
            if result.ok and result.data is not None:
                hits = [hit.url for hit in result.data.hits]
                urls.extend(sorted(hits, key=lambda url: _candidate_rank(url, _host(url))))

        seen: set[str] = set()
        unique: list[str] = []
        for url in urls:
            if url not in seen and url.startswith(("http://", "https://")):
                seen.add(url)
                unique.append(url)
        return unique

    @staticmethod
    def _no_data(target: ScopeTarget) -> SourceDocumentDraft:
        return SourceDocumentDraft(
            scope_key=target.key,
            source_type="pricing",
            platform="official",
            url="",
            status="no_data",
            fetched_at=datetime.now(timezone.utc),
        )
