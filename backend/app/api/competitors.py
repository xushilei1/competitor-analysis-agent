"""竞品接口：推荐发现（FR-002）与手动添加前校验（AC-006）。"""

from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, Depends, Request

from app.api.deps import get_product_service, get_settings_dep
from app.config import Settings
from app.errors import AppError, ErrorCode
from app.schemas.products import (
    CompetitorCandidateOut,
    DiscoverRequest,
    DiscoverResponse,
    ValidateCompetitorRequest,
    ValidateCompetitorResponse,
)
from app.services.products import ProductService
from app.tools.context import BudgetState, ToolContext
from app.tools.fetch_page import FetchPageInput

router = APIRouter(prefix="/api/v1", tags=["competitors"])


@router.post("/competitors/discover", response_model=DiscoverResponse)
async def discover_competitors(
    payload: DiscoverRequest,
    service: ProductService = Depends(get_product_service),
) -> DiscoverResponse:
    candidates = await service.discover(payload.product.model_dump(mode="json"))
    return DiscoverResponse(
        candidates=[
            CompetitorCandidateOut(
                name=c.name, website_url=c.website_url, reason=c.reason
            )
            for c in candidates
        ]
    )


@router.post("/competitors/validate", response_model=ValidateCompetitorResponse)
async def validate_competitor(
    payload: ValidateCompetitorRequest,
    request: Request,
    settings: Settings = Depends(get_settings_dep),
) -> ValidateCompetitorResponse:
    """手动添加竞品前的可达性校验（AC-006）：不可访问或非有效页面则拒绝加入清单。"""
    url = payload.url.strip()
    if not url.startswith(("http://", "https://")) or " " in url:
        raise AppError(
            ErrorCode.INVALID_COMPETITOR,
            "竞品 URL 必须以 http:// 或 https:// 开头",
            status_code=422,
        )

    registry = request.app.state.registry
    ctx = ToolContext(
        deadline=time.time() + 20,
        budget=BudgetState(limit_usd=settings.max_job_cost_usd),
    )
    try:
        result = await asyncio.wait_for(
            registry.get("fetch_page").run(
                ctx, FetchPageInput(url=url, render_js=False)
            ),
            timeout=25,
        )
    except Exception:  # noqa: BLE001 — 超时/工具异常统一按不可访问处理
        result = None

    if result is None or not result.ok or result.data is None:
        code = (
            result.error.code
            if (result is not None and result.error is not None)
            else "SOURCE_UNAVAILABLE"
        )
        if code == "SSRF_BLOCKED":
            message = "该 URL 不被允许（仅支持公开可访问的地址）"
        elif code == "INVALID_INPUT":
            message = "该 URL 格式无效"
        else:
            message = "该 URL 无法访问，请确认后重试"
        raise AppError(
            ErrorCode.INVALID_COMPETITOR,
            message,
            status_code=422,
            details={"reason": code},
        )

    page = result.data
    content = (page.markdown or "").strip()
    if len(content) < 40 and not page.title:
        raise AppError(
            ErrorCode.INVALID_COMPETITOR,
            "该页面内容不足，可能不是有效的产品官网",
            status_code=422,
        )
    return ValidateCompetitorResponse(url=page.final_url or url, title=page.title)
