"""报告查看与管理接口（FR-010 ~ FR-018）。"""

from __future__ import annotations

import asyncio
import json
from typing import Literal

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    get_anon_session_id,
    get_client_ip,
    get_session,
    get_settings_dep,
)
from app.config import Settings
from app.errors import AppError, ErrorCode
from app.llm.providers.deepseek import LLMError
from app.schemas.jobs import RerunResponse
from app.schemas.report_v1 import ReportContentV1
from app.schemas.reports import (
    LanguageUpdateRequest,
    LinkUpdateRequest,
    LinkUpdateResponse,
    ReportResponse,
)
from app.services import jobs as job_service
from app.services.export import render_json, render_markdown, render_pdf
from app.services.ip import hash_ip
from app.services.localize import localize_report_content

router = APIRouter(prefix="/api/v1", tags=["reports"])


def _to_response(report_id: str, schema_version: str, content: ReportContentV1) -> ReportResponse:
    return ReportResponse(
        report_id=report_id,
        schema_version=schema_version,
        generated_at=content.generated_at,
        content=content,
    )


@router.get("/reports/{access_token}", response_model=ReportResponse)
async def get_report(
    access_token: str,
    session: AsyncSession = Depends(get_session),
) -> ReportResponse:
    report = await job_service.lookup_report_by_access_token(session, access_token)
    content = ReportContentV1.model_validate(report.content_json)
    return _to_response(report.id, report.schema_version, content)


@router.delete("/reports/{access_token}", status_code=204)
async def delete_report(
    access_token: str,
    session: AsyncSession = Depends(get_session),
    manage_token: str | None = Header(default=None, alias="X-Manage-Token"),
) -> Response:
    report = await job_service.require_report_manage(session, access_token, manage_token)
    await job_service.delete_report(session, report)
    return Response(status_code=204)


@router.post("/reports/{access_token}/rerun", status_code=201, response_model=RerunResponse)
async def rerun_report(
    access_token: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings_dep),
    manage_token: str | None = Header(default=None, alias="X-Manage-Token"),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> RerunResponse:
    report = await job_service.require_report_manage(session, access_token, manage_token)
    session_owner = get_anon_session_id(request)
    ip = get_client_ip(request)
    job, job_token, duplicate = await job_service.rerun_report(
        session,
        report=report,
        session_id=session_owner,
        ip_hash=hash_ip(ip, settings.ip_hash_salt),
        settings=settings,
        idempotency_key=idempotency_key,
    )
    return RerunResponse(job_token=job_token, status=job.status, duplicate=duplicate)


@router.patch("/reports/{access_token}", response_model=LinkUpdateResponse)
async def update_report_link(
    access_token: str,
    payload: LinkUpdateRequest,
    session: AsyncSession = Depends(get_session),
    manage_token: str | None = Header(default=None, alias="X-Manage-Token"),
) -> LinkUpdateResponse:
    report = await job_service.require_report_manage(session, access_token, manage_token)
    result = await job_service.update_report_link(
        session,
        report,
        expires_at=payload.expires_at,
        regenerate_access_link=payload.regenerate_access_link,
        revoke=payload.revoke,
    )
    return LinkUpdateResponse(**result)


@router.get("/reports/{access_token}/export")
async def export_report(
    access_token: str,
    format: Literal["md", "json", "pdf"] = Query(default="md"),
    session: AsyncSession = Depends(get_session),
) -> Response:
    """FR-014：导出 Markdown / PDF / JSON，内容与在线报告一致（含来源 URL 与抓取时间）。"""
    report = await job_service.lookup_report_by_access_token(session, access_token)
    content = ReportContentV1.model_validate(report.content_json)

    if format == "json":
        body = json.dumps(render_json(content), ensure_ascii=False, indent=2).encode("utf-8")
        media_type = "application/json; charset=utf-8"
        filename = f"report-{report.id}.json"
    elif format == "md":
        body = render_markdown(content).encode("utf-8")
        media_type = "text/markdown; charset=utf-8"
        filename = f"report-{report.id}.md"
    else:
        body = await asyncio.to_thread(render_pdf, content)
        media_type = "application/pdf"
        filename = f"report-{report.id}.pdf"

    return Response(
        content=body,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/reports/{access_token}/language", response_model=ReportResponse)
async def switch_report_language(
    access_token: str,
    payload: LanguageUpdateRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    manage_token: str | None = Header(default=None, alias="X-Manage-Token"),
) -> ReportResponse:
    """FR-018：切换报告语言（不重新采集）。

    - 携带有效 X-Manage-Token：翻译结果写回报告（持久化）；
    - 无管理凭证（只读访问者）：仅返回目标语言版本，不修改报告。
    """
    persist = bool(manage_token and manage_token.strip())
    if persist:
        report = await job_service.require_report_manage(session, access_token, manage_token)
    else:
        report = await job_service.lookup_report_by_access_token(session, access_token)

    content = ReportContentV1.model_validate(report.content_json)
    if content.language == payload.language:
        return _to_response(report.id, report.schema_version, content)

    llm = request.app.state.llm
    try:
        localized = await localize_report_content(
            content=content, target_language=payload.language, llm=llm
        )
    except LLMError as exc:
        raise AppError(
            ErrorCode.UPSTREAM_UNAVAILABLE, "报告语言服务暂时不可用，请稍后重试", status_code=503
        ) from exc

    if persist:
        report.content_json = localized.model_dump(mode="json")
        await session.commit()
    return _to_response(report.id, report.schema_version, localized)
