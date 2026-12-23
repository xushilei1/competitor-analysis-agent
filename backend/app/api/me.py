"""本机历史接口（FR-012）：基于匿名会话 Cookie。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_anon_session_id, get_session
from app.schemas.jobs import HistoryReportItem, HistoryResponse
from app.services import jobs as job_service

router = APIRouter(prefix="/api/v1", tags=["me"])


@router.get("/me/reports", response_model=HistoryResponse)
async def list_my_reports(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> HistoryResponse:
    session_id = get_anon_session_id(request)
    items = await job_service.list_local_history(session, session_id)
    return HistoryResponse(
        reports=[
            HistoryReportItem(
                report_id=item["report_id"],
                title=item["title"],
                product_name=item["product_name"],
                competitor_names=item["competitor_names"],
                created_at=item["created_at"],
                expires_at=item["expires_at"],
                access_token=item["access_token"],
                link_active=item.get("link_active", True),
                schema_version=item["schema_version"],
            )
            for item in items
        ]
    )
