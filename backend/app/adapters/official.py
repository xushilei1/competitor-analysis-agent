"""官网来源适配器：首页 / About（设计文档 §11.2）。"""

from __future__ import annotations

from datetime import datetime, timezone

from app.adapters.base import ScopeTarget, SourceDocumentDraft
from app.tools.context import ToolContext
from app.tools.fetch_page import FetchPageInput
from app.tools.registry import ToolRegistry, ToolResult
from app.tools.search_web import SearchWebInput

SNIPPET_MAX_CHARS = 2000


class OfficialAdapter:
    source_type = "official"

    def __init__(self, registry: ToolRegistry) -> None:
        self._registry = registry

    async def collect(self, ctx: ToolContext, target: ScopeTarget) -> list[SourceDocumentDraft]:
        url = target.website_url
        if not url:
            url = await self._discover_homepage(ctx, target.name)

        if not url:
            return [
                SourceDocumentDraft(
                    scope_key=target.key,
                    source_type="official",
                    platform="official",
                    url="",
                    status="no_data",
                    fetched_at=datetime.now(timezone.utc),
                )
            ]

        fetch_tool = self._registry.get("fetch_page")
        result: ToolResult = await fetch_tool.run(ctx, FetchPageInput(url=url, render_js=False))
        if result.cost_usd:
            ctx.budget.add(result.cost_usd)
        if not result.ok or result.data is None:
            return [
                SourceDocumentDraft(
                    scope_key=target.key,
                    source_type="official",
                    platform="official",
                    url=url,
                    status="unavailable",
                    error_code=result.error.code if result.error else "SOURCE_UNAVAILABLE",
                    fetched_at=datetime.now(timezone.utc),
                )
            ]

        page = result.data
        if not page.markdown.strip():
            return [
                SourceDocumentDraft(
                    scope_key=target.key,
                    source_type="official",
                    platform="official",
                    url=url,
                    final_url=page.final_url,
                    title=page.title,
                    status="no_data",
                    content_hash=page.content_hash,
                    fetched_at=page.fetched_at,
                )
            ]

        return [
            SourceDocumentDraft(
                scope_key=target.key,
                source_type="official",
                platform="official",
                url=url,
                final_url=page.final_url,
                title=page.title,
                snippet=page.markdown[:SNIPPET_MAX_CHARS],
                content_hash=page.content_hash,
                fetched_at=page.fetched_at,
                status="ok",
                truncated=page.truncated,
                markdown=page.markdown,
            )
        ]

    async def _discover_homepage(self, ctx: ToolContext, name: str) -> str | None:
        search_tool = self._registry.get("search_web")
        result = await search_tool.run(
            ctx, SearchWebInput(query=f"{name} official site", max_results=5)
        )
        if result.cost_usd:
            ctx.budget.add(result.cost_usd)
        if not result.ok or result.data is None:
            return None
        for hit in result.data.hits:
            if hit.url.startswith(("http://", "https://")):
                return hit.url
        return None
