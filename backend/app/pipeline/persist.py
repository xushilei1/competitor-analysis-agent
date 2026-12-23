"""persist 阶段（设计文档 §6.6）：写报告行、访问链接与终态。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import AnalysisJob, Report, ReportLink
from app.schemas.report_v1 import ReportContentV1
from app.services import tokens as token_service
from app.services.events import add_job_event
from app.utils.ids import uuid7


async def persist_report(
    *,
    sessionmaker: async_sessionmaker[AsyncSession],
    settings: Settings,
    job_id: str,
    session_id: str,
    report_content: ReportContentV1,
    terminal_status: str,
) -> tuple[str, str]:
    """返回 (access_token, manage_token)。

    说明：`report_links.token_plain` 保存令牌明文，仅供创建浏览器通过
    `GET /jobs/{job_token}` 取回报告访问链接与管理凭证；所有校验仍以 `token_hash` 为准。
    """
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=settings.report_retention_days)
    access_token = token_service.generate_access_token()
    manage_token = token_service.generate_manage_token()

    async with sessionmaker() as session:
        report = Report(
            id=report_content.report_id,
            job_id=job_id,
            session_id=session_id,
            schema_version=report_content.schema_version,
            content_json=report_content.model_dump(mode="json"),
            status="active",
            expires_at=expires_at,
        )
        session.add(report)
        for kind, token in (("access", access_token), ("manage", manage_token)):
            session.add(
                ReportLink(
                    id=uuid7(),
                    report_id=report.id,
                    kind=kind,
                    token_hash=token_service.hash_token(token),
                    token_prefix=token_service.token_prefix(token),
                    token_plain=token,
                    expires_at=expires_at,
                )
            )
        job = await session.get(AnalysisJob, job_id)
        if job is not None:
            job.status = terminal_status
            job.stage = "persist"
            job.finished_at = now
            job.lease_expires_at = None
            snapshot = dict(job.progress_json or {})
            snapshot.update({"stage": "persist", "percent": 100.0})
            job.progress_json = snapshot
        await add_job_event(session, job_id, "done", {"status": terminal_status, "percent": 100.0})
        await session.commit()
    return access_token, manage_token
