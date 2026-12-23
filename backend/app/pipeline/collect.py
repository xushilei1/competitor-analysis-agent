"""collect 阶段（M1：official + pricing；设计文档 §6.3）。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.adapters.base import ScopeTarget, SourceDocumentDraft
from app.adapters.official import OfficialAdapter
from app.adapters.pricing import PricingAdapter
from app.adapters.reviews import ReviewsAdapter
from app.adapters.social import SocialAdapter
from app.models import AnalysisJob, JobEvent, SourceDocument
from app.observability import get_logger
from app.pipeline.labels import LabelInput
from app.services.events import add_job_event
from app.tools.context import ToolContext
from app.tools.cost_policy import should_skip_noncore
from app.tools.registry import ToolRegistry
from app.utils.ids import uuid7

logger = get_logger("app.pipeline.collect")

UNIT_CONCURRENCY = 4
SOURCE_STATUSES = ("ok", "partial", "no_data", "unavailable")


@dataclass
class CollectedDoc:
    doc_id: str
    draft: SourceDocumentDraft


def build_scopes(
    product_json: dict[str, Any], competitors_json: list[dict[str, Any]]
) -> list[ScopeTarget]:
    scopes = [
        ScopeTarget(
            key="main",
            name=str(product_json.get("name", "")),
            website_url=product_json.get("website_url") or None,
        )
    ]
    for index, competitor in enumerate(competitors_json, start=1):
        scopes.append(
            ScopeTarget(
                key=f"c{index}",
                name=str(competitor.get("name", "")),
                website_url=competitor.get("website_url") or None,
            )
        )
    return scopes


def _unit_status(drafts: list[SourceDocumentDraft]) -> str:
    statuses = [draft.status for draft in drafts]
    for candidate in ("ok", "partial", "no_data"):
        if candidate in statuses:
            return candidate
    return "unavailable"


async def _run_unit(
    registry: ToolRegistry, ctx: ToolContext, scope: ScopeTarget, source_type: str
) -> list[SourceDocumentDraft]:
    adapter = {
        "official": OfficialAdapter(registry),
        "pricing": PricingAdapter(registry),
        "reviews": ReviewsAdapter(registry),
        "social": SocialAdapter(registry),
    }[source_type]
    try:
        drafts = await adapter.collect(ctx, scope)
    except Exception as exc:  # noqa: BLE001 — 单元异常绝不冒泡中断任务（AC-010）
        logger.warning(
            "collect_unit_error",
            scope_key=scope.key,
            source_type=source_type,
            exc_type=type(exc).__name__,
        )
        drafts = [
            SourceDocumentDraft(
                scope_key=scope.key,
                source_type=source_type,  # type: ignore[arg-type]
                platform="official",
                url="",
                status="unavailable",
                error_code="SOURCE_UNAVAILABLE",
                fetched_at=datetime.now(timezone.utc),
            )
        ]
    if not drafts:
        drafts = [
            SourceDocumentDraft(
                scope_key=scope.key,
                source_type=source_type,  # type: ignore[arg-type]
                platform="official",
                url="",
                status="no_data",
                fetched_at=datetime.now(timezone.utc),
            )
        ]
    return drafts


async def _run_manual_unit(
    registry: ToolRegistry, ctx: ToolContext, scope: ScopeTarget, url: str
) -> list[SourceDocumentDraft]:
    """FR-019 手动补充来源：直接抓取用户提供的 URL，作为该 scope 的补充来源。"""
    from app.tools.fetch_page import FetchPageInput

    try:
        result = await registry.get("fetch_page").run(
            ctx, FetchPageInput(url=url, render_js=False)
        )
    except Exception:  # noqa: BLE001
        result = None
    if result is None or not result.ok or result.data is None:
        code = result.error.code if (result is not None and result.error is not None) else "SOURCE_UNAVAILABLE"
        return [
            SourceDocumentDraft(
                scope_key=scope.key,
                source_type="official",
                platform="manual",
                url=url,
                status="unavailable",
                error_code=code,
                fetched_at=datetime.now(timezone.utc),
            )
        ]
    page = result.data
    if not page.markdown.strip():
        return [
            SourceDocumentDraft(
                scope_key=scope.key,
                source_type="official",
                platform="manual",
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
            scope_key=scope.key,
            source_type="official",
            platform="manual",
            url=url,
            final_url=page.final_url,
            title=page.title,
            snippet=page.markdown[:2000],
            content_hash=page.content_hash,
            fetched_at=page.fetched_at,
            status="ok",
            truncated=page.truncated,
            markdown=page.markdown,
        )
    ]


async def collect_stage(
    *,
    sessionmaker: async_sessionmaker[AsyncSession],
    job_id: str,
    scopes: list[ScopeTarget],
    registry: ToolRegistry,
    ctx: ToolContext,
    skip_source_types: set[str] | None = None,
    extra_urls: list[dict[str, str]] | None = None,
) -> list[CollectedDoc]:
    skip = skip_source_types or set()
    adapters = [
        item
        for item in (
            ("official", OfficialAdapter(registry)),
            ("pricing", PricingAdapter(registry)),
            ("reviews", ReviewsAdapter(registry)),
            ("social", SocialAdapter(registry)),
        )
        if item[0] not in skip
    ]
    # (scope, source_type, manual_url)；manual_url 非空时为 FR-019 手动补充来源
    units: list[tuple[ScopeTarget, str, str | None]] = [
        (scope, source_type, None) for scope in scopes for source_type, _ in adapters
    ]
    scope_by_key = {scope.key: scope for scope in scopes}
    for extra in extra_urls or []:
        target_scope = scope_by_key.get(str(extra.get("scope_key", "main")))
        url = str(extra.get("url", "")).strip()
        if target_scope is not None and url:
            units.append((target_scope, "official", url))
    total_units = len(units)
    completed = 0
    progress_units: list[dict[str, Any]] = []
    collected: list[CollectedDoc] = []
    progress_lock = asyncio.Lock()
    semaphore = asyncio.Semaphore(UNIT_CONCURRENCY)

    async def persist_drafts(scope: ScopeTarget, source_type: str, drafts: list[SourceDocumentDraft]) -> None:
        async with sessionmaker() as session:
            seen_urls: set[str] = set()
            for draft in drafts:
                url = draft.url or ""
                dedupe_key = f"{draft.platform}|{url}"
                if dedupe_key in seen_urls:
                    continue
                seen_urls.add(dedupe_key)
                doc_id = uuid7()
                row = SourceDocument(
                    id=doc_id,
                    job_id=job_id,
                    scope_key=draft.scope_key,
                    source_type=draft.source_type,
                    platform=draft.platform,
                    url=url,
                    final_url=draft.final_url,
                    title=(draft.title or None) and draft.title[:512],
                    snippet=draft.snippet,
                    content_hash=draft.content_hash,
                    fetched_at=draft.fetched_at or datetime.now(timezone.utc),
                    status=draft.status,
                    error_code=draft.error_code,
                    truncated=draft.truncated,
                )
                session.add(row)
                collected.append(CollectedDoc(doc_id=doc_id, draft=draft))
            await session.commit()

    async def worker(scope: ScopeTarget, source_type: str, manual_url: str | None) -> None:
        nonlocal completed
        async with semaphore:
            if manual_url is not None:
                drafts = await _run_manual_unit(registry, ctx, scope, manual_url)
            elif should_skip_noncore(ctx.budget, source_type):
                # 成本护栏 ≥90%：剩余未开始的非核心单元标记为 unavailable（原因 cost_budget），不静默
                logger.warning(
                    "collect_unit_skipped_by_budget",
                    scope_key=scope.key,
                    source_type=source_type,
                    budget_ratio=ctx.budget.ratio,
                )
                drafts = [
                    SourceDocumentDraft(
                        scope_key=scope.key,
                        source_type=source_type,  # type: ignore[arg-type]
                        platform=source_type,
                        url="",
                        status="unavailable",
                        error_code="cost_budget",
                        fetched_at=datetime.now(timezone.utc),
                    )
                ]
            else:
                drafts = await _run_unit(registry, ctx, scope, source_type)
        await persist_drafts(scope, source_type, drafts)
        status = _unit_status(drafts)
        async with progress_lock:
            completed += 1
            unit_status = status
            progress_units.append(
                {
                    "competitor_key": scope.key,
                    "source_type": source_type,
                    "platform": "manual" if manual_url else None,
                    "status": unit_status,
                }
            )
            percent = round(completed / total_units * 70, 1) if total_units else 0.0
            progress_snapshot = {
                "stage": "collect",
                "completed_units": completed,
                "total_units": total_units,
                "percent": percent,
                "units": list(progress_units),
            }
            # 在锁内写库：保证进度快照与事件 seq 的提交顺序一致（避免后提交的旧快照覆盖新快照）
            async with sessionmaker() as session:
                job = await session.get(AnalysisJob, job_id)
                if job is not None:
                    job.progress_json = progress_snapshot
                job_event_payload = {
                    "stage": "collect",
                    "competitor_key": scope.key,
                    "source_type": source_type,
                    "status": status,
                    "completed_units": completed,
                    "total_units": total_units,
                    "percent": percent,
                }
                await add_job_event(session, job_id, "progress", job_event_payload)
                await session.commit()

    await asyncio.gather(
        *(worker(scope, source_type, manual_url) for scope, source_type, manual_url in units)
    )
    return collected


def labels_from_collected(collected: list[CollectedDoc]) -> list[LabelInput]:
    return [
        LabelInput(
            doc_id=doc.doc_id,
            scope_key=doc.draft.scope_key,
            source_type=doc.draft.source_type,
            platform=doc.draft.platform,
            url=doc.draft.url or "",
            status=doc.draft.status,
        )
        for doc in collected
    ]


def labels_from_rows(rows: list[SourceDocument]) -> list[LabelInput]:
    return [
        LabelInput(
            doc_id=row.id,
            scope_key=row.scope_key,
            source_type=row.source_type,
            platform=row.platform,
            url=row.url or "",
            status=row.status,
        )
        for row in rows
    ]


async def load_source_documents(
    sessionmaker: async_sessionmaker[AsyncSession], job_id: str
) -> list[SourceDocument]:
    async with sessionmaker() as session:
        result = await session.scalars(
            select(SourceDocument).where(SourceDocument.job_id == job_id)
        )
        return list(result)
