"""评论来源适配器：调用 fetch_reviews 工具，每个平台产出独立 SourceDocumentDraft。"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone

from app.adapters.base import ScopeTarget, SourceDocumentDraft
from app.adapters.official import SNIPPET_MAX_CHARS
from app.tools.context import ToolContext
from app.tools.fetch_reviews import FetchReviewsInput
from app.tools.registry import ToolRegistry


class ReviewsAdapter:
    source_type = "reviews"

    def __init__(self, registry: ToolRegistry) -> None:
        self._registry = registry

    async def collect(self, ctx: ToolContext, target: ScopeTarget) -> list[SourceDocumentDraft]:
        tool = self._registry.get("fetch_reviews")
        result = await tool.run(
            ctx,
            FetchReviewsInput(product_name=target.name, website=target.website_url),
        )
        if result.cost_usd:
            ctx.budget.add(result.cost_usd)
        if not result.ok or result.data is None:
            code = result.error.code if result.error else "SOURCE_UNAVAILABLE"
            return [
                SourceDocumentDraft(
                    scope_key=target.key,
                    source_type="reviews",
                    platform="reviews",
                    url="",
                    status="unavailable",
                    error_code=code,
                    fetched_at=datetime.now(timezone.utc),
                )
            ]

        drafts: list[SourceDocumentDraft] = []
        for collection in result.data.collections:
            markdown = collection.markdown or ""
            status = collection.status
            if status == "ok" and not markdown.strip():
                status = "no_data"
            drafts.append(
                SourceDocumentDraft(
                    scope_key=target.key,
                    source_type="reviews",
                    platform=collection.platform,
                    url=collection.url or "",
                    title=collection.title,
                    snippet=markdown[:SNIPPET_MAX_CHARS] or None,
                    content_hash=hashlib.sha256(markdown.encode("utf-8")).hexdigest()
                    if markdown
                    else None,
                    fetched_at=collection.fetched_at,
                    status=status,
                    error_code=collection.error_code,
                    markdown=markdown or None,
                )
            )
        if not drafts:
            drafts.append(
                SourceDocumentDraft(
                    scope_key=target.key,
                    source_type="reviews",
                    platform="reviews",
                    url="",
                    status="no_data",
                    fetched_at=datetime.now(timezone.utc),
                )
            )
        return drafts
