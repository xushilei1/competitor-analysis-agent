"""任务服务：创建（含幂等）、查询、取消、报告链接取回（设计文档 §6.2 / §6.7 / §8）。"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sqlalchemy import update

from app.config import Settings
from app.errors import AppError, ErrorCode
from app.models import AnalysisJob, Report, ReportLink, SourceDocument
from app.schemas.jobs import JobCreateRequest, JobOptions, TERMINAL_STATUSES
from app.services import tokens as token_service
from app.services.events import add_job_event
from app.services.rate_limit import enforce_job_limits
from app.utils.ids import uuid7

MIN_COMPETITORS = 1
MAX_COMPETITORS = 6
ACTIVE_STATUSES = ("queued", "running")


def _is_http_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def derive_idempotency_key(session_id: str, payload: JobCreateRequest) -> str:
    """未携带 Idempotency-Key 时由服务端派生（设计文档 §8.1）。"""
    canonical = json.dumps(
        payload.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(f"{session_id}:{canonical}".encode("utf-8")).hexdigest()


def validate_job_payload(payload: JobCreateRequest) -> None:
    if not payload.product.name.strip():
        raise AppError(ErrorCode.VALIDATION_FAILED, "产品名称不能为空", status_code=422)
    if payload.product.website_url and not _is_http_url(payload.product.website_url):
        raise AppError(
            ErrorCode.VALIDATION_FAILED, "产品官网 URL 必须以 http:// 或 https:// 开头", status_code=422
        )
    if len(payload.competitors) < MIN_COMPETITORS:
        raise AppError(
            ErrorCode.INSUFFICIENT_COMPETITORS,
            "至少保留 1 个竞品",
            status_code=422,
            details={"min": MIN_COMPETITORS},
        )
    if len(payload.competitors) > MAX_COMPETITORS:
        raise AppError(
            ErrorCode.INVALID_COMPETITOR,
            f"竞品数量上限为 {MAX_COMPETITORS} 个",
            status_code=422,
            details={"max": MAX_COMPETITORS},
        )
    for competitor in payload.competitors:
        if not competitor.name.strip() or not _is_http_url(competitor.website_url):
            raise AppError(
                ErrorCode.INVALID_COMPETITOR,
                f"竞品“{competitor.name}”的官网 URL 无效",
                status_code=422,
            )
    valid_scopes = {"main"} | {f"c{i}" for i in range(1, len(payload.competitors) + 1)}
    for extra in payload.options.extra_urls:
        if not _is_http_url(extra.url):
            raise AppError(
                ErrorCode.VALIDATION_FAILED,
                "补充来源 URL 必须以 http:// 或 https:// 开头",
                status_code=422,
            )
        if extra.scope_key not in valid_scopes:
            raise AppError(
                ErrorCode.VALIDATION_FAILED,
                f"补充来源的产品范围无效：{extra.scope_key}",
                status_code=422,
            )


async def create_job(
    session: AsyncSession,
    *,
    session_id: str,
    ip_hash: str,
    payload: JobCreateRequest,
    idempotency_key: str | None,
    settings: Settings | None = None,
) -> tuple[AnalysisJob, str | None, bool]:
    """返回 (job, job_token 或 None（重复提交时）, duplicate)。"""
    validate_job_payload(payload)

    key = (idempotency_key or "").strip() or derive_idempotency_key(session_id, payload)
    if len(key) > 128:
        key = hashlib.sha256(key.encode("utf-8")).hexdigest()

    existing = await session.scalar(
        select(AnalysisJob).where(
            AnalysisJob.session_id == session_id,
            AnalysisJob.idempotency_key == key,
            AnalysisJob.status.in_(ACTIVE_STATUSES),
        )
    )
    if existing is not None:
        return existing, None, True

    if settings is not None:
        # 限流：会话并发 + IP 每日（预占 counts，随事务提交；回滚则不计）
        await enforce_job_limits(
            session, session_id=session_id, ip_hash=ip_hash, settings=settings
        )

    job_token = token_service.generate_job_token()
    options: JobOptions = payload.options
    job = AnalysisJob(
        id=uuid7(),
        session_id=session_id,
        ip_hash=ip_hash,
        product_json=payload.product.model_dump(mode="json"),
        competitors_json=[c.model_dump(mode="json") for c in payload.competitors],
        options_json=options.model_dump(mode="json"),
        status="queued",
        stage="queued",
        idempotency_key=key,
        progress_json={
            "stage": "queued",
            "completed_units": 0,
            "total_units": len(payload.competitors) + 1,
            "percent": 0.0,
            "units": [],
        },
        job_token_hash=token_service.hash_token(job_token),
    )
    session.add(job)
    try:
        await session.commit()
    except IntegrityError:
        # 并发双击：非终态幂等唯一索引兜底
        await session.rollback()
        winner = await session.scalar(
            select(AnalysisJob).where(
                AnalysisJob.session_id == session_id,
                AnalysisJob.idempotency_key == key,
                AnalysisJob.status.in_(ACTIVE_STATUSES),
            )
        )
        if winner is None:
            raise
        return winner, None, True
    return job, job_token, False


async def find_job_by_token(session: AsyncSession, job_token: str) -> AnalysisJob | None:
    return await session.scalar(
        select(AnalysisJob).where(
            AnalysisJob.job_token_hash == token_service.hash_token(job_token)
        )
    )


async def get_report_access_token(session: AsyncSession, job_id: str) -> str | None:
    """任务成功后，返回其有效访问链接的 token（供创建浏览器取回报告）。"""
    _, access_token, _ = await get_active_report_tokens(session, job_id)
    return access_token


def _link_is_live(link: ReportLink, now: datetime) -> bool:
    if link.revoked_at is not None or link.replaced_at is not None:
        return False
    if link.expires_at is not None and _naive_utc(link.expires_at) <= now:
        return False
    return link.token_plain is not None


async def get_active_report_tokens(
    session: AsyncSession, job_id: str
) -> tuple[str | None, str | None, str | None]:
    """返回 (report_id, access_token, manage_token)；任务无有效报告时全为 None。"""
    now = datetime.now(timezone.utc)
    report = await session.scalar(
        select(Report)
        .where(Report.job_id == job_id, Report.status == "active")
        .order_by(Report.created_at.desc())
        .limit(1)
    )
    if report is None:
        return None, None, None
    links = list(
        await session.scalars(select(ReportLink).where(ReportLink.report_id == report.id))
    )
    access_token: str | None = None
    manage_token: str | None = None
    for link in links:
        if not _link_is_live(link, now):
            continue
        if link.kind == "access" and access_token is None:
            access_token = link.token_plain
        elif link.kind == "manage" and manage_token is None:
            manage_token = link.token_plain
    if access_token is None:
        return None, None, None
    return report.id, access_token, manage_token


async def require_report_manage(
    session: AsyncSession, access_token: str, manage_token: str | None
) -> Report:
    """校验 access_token + X-Manage-Token；返回可管理的报告。

    管理操作允许使用已知但已过期/已撤销/已被替换的 access_token（仍必须持有有效管理 token），
    以便在链接失效后重新生成访问链接：
    - access_token 不存在 / 报告已删除 → 404 ERR_REPORT_NOT_FOUND；
    - manage_token 缺失或无效 → 404 ERR_MANAGE_TOKEN_INVALID（不区分具体原因）。
    """
    link = await session.scalar(
        select(ReportLink).where(
            ReportLink.token_hash == token_service.hash_token(access_token),
            ReportLink.kind == "access",
        )
    )
    if link is None:
        raise AppError(ErrorCode.REPORT_NOT_FOUND, "报告不存在或链接无效", status_code=404)
    report = await session.get(Report, link.report_id)
    if report is None or report.status != "active":
        raise AppError(ErrorCode.REPORT_NOT_FOUND, "报告不存在或已删除", status_code=404)
    if not manage_token or not manage_token.strip():
        raise AppError(
            ErrorCode.MANAGE_TOKEN_INVALID, "管理凭证缺失或无效", status_code=404
        )
    token_hash = token_service.hash_token(manage_token.strip())
    manage_link = await session.scalar(
        select(ReportLink).where(
            ReportLink.report_id == report.id,
            ReportLink.kind == "manage",
            ReportLink.token_hash == token_hash,
        )
    )
    if manage_link is None or manage_link.revoked_at is not None:
        raise AppError(
            ErrorCode.MANAGE_TOKEN_INVALID, "管理凭证缺失或无效", status_code=404
        )
    return report


async def update_report_link(
    session: AsyncSession,
    report: Report,
    *,
    expires_at: datetime | None = None,
    regenerate_access_link: bool = False,
    revoke: bool = False,
) -> dict[str, Any]:
    """FR-015：设置/修改访问有效期、撤销、重新生成访问链接。"""
    now = datetime.now(timezone.utc)
    if expires_at is not None and _naive_utc(expires_at) <= now:
        raise AppError(
            ErrorCode.VALIDATION_FAILED, "访问有效期必须晚于当前时间", status_code=422
        )

    access_links = list(
        await session.scalars(
            select(ReportLink)
            .where(ReportLink.report_id == report.id, ReportLink.kind == "access")
            .order_by(ReportLink.created_at)
        )
    )

    if expires_at is not None:
        for link in access_links:
            if link.replaced_at is None and link.revoked_at is None:
                link.expires_at = expires_at

    if revoke:
        for link in access_links:
            if link.revoked_at is None:
                link.revoked_at = now

    new_token: str | None = None
    if regenerate_access_link:
        live_links = [
            link for link in access_links if link.replaced_at is None and link.revoked_at is None
        ]
        base_expiry = (
            expires_at
            or (live_links[-1].expires_at if live_links else None)
            or report.expires_at
        )
        for link in live_links:
            link.replaced_at = now
        new_token = token_service.generate_access_token()
        session.add(
            ReportLink(
                id=uuid7(),
                report_id=report.id,
                kind="access",
                token_hash=token_service.hash_token(new_token),
                token_prefix=token_service.token_prefix(new_token),
                token_plain=new_token,
                expires_at=base_expiry,
            )
        )
        await session.flush()
        active_expiry = base_expiry
        active_token: str | None = new_token
    else:
        live_links = [
            link
            for link in access_links
            if _link_is_live(link, now) and link.replaced_at is None and link.revoked_at is None
        ]
        active_link = live_links[-1] if live_links else None
        active_expiry = active_link.expires_at if active_link else None
        active_token = active_link.token_plain if active_link else None

    await session.commit()
    return {
        "report_id": report.id,
        "access_token": active_token,
        "expires_at": active_expiry,
        "revoked": bool(revoke) or active_token is None,
    }


async def delete_report(session: AsyncSession, report: Report) -> None:
    """删除报告（AC-032）：内容清空、链接全部撤销、关联采集片段清空。"""
    now = datetime.now(timezone.utc)
    report.status = "deleted"
    report.deleted_at = now
    report.content_json = None
    await session.execute(
        update(ReportLink)
        .where(ReportLink.report_id == report.id, ReportLink.revoked_at.is_(None))
        .values(revoked_at=now)
        .execution_options(synchronize_session=False)
    )
    await session.execute(
        update(SourceDocument)
        .where(SourceDocument.job_id == report.job_id)
        .values(snippet=None)
        .execution_options(synchronize_session=False)
    )
    await session.commit()


async def rerun_report(
    session: AsyncSession,
    *,
    report: Report,
    session_id: str,
    ip_hash: str,
    settings: Settings,
    idempotency_key: str | None = None,
) -> tuple[AnalysisJob, str | None, bool]:
    """用原报告的任务配置创建新任务（FR-012）；同样受限流与幂等约束。"""
    original = await session.get(AnalysisJob, report.job_id)
    if original is None:
        raise AppError(ErrorCode.REPORT_NOT_FOUND, "报告不存在或链接无效", status_code=404)
    payload = JobCreateRequest.model_validate(
        {
            "product": original.product_json,
            "competitors": original.competitors_json,
            "options": original.options_json,
        }
    )
    return await create_job(
        session,
        session_id=session_id,
        ip_hash=ip_hash,
        payload=payload,
        idempotency_key=idempotency_key,
        settings=settings,
    )


async def list_local_history(
    session: AsyncSession, session_id: str
) -> list[dict[str, Any]]:
    """本机历史（FR-012）：该匿名会话创建的有效报告，按创建时间倒序。"""
    now = datetime.now(timezone.utc)
    reports = list(
        await session.scalars(
            select(Report)
            .where(Report.session_id == session_id, Report.status == "active")
            .order_by(Report.created_at.desc())
        )
    )
    items: list[dict[str, Any]] = []
    for report in reports:
        links = list(
            await session.scalars(
                select(ReportLink)
                .where(ReportLink.report_id == report.id, ReportLink.kind == "access")
                .order_by(ReportLink.created_at.desc())
            )
        )
        live_link = next(
            (
                link
                for link in links
                if _link_is_live(link, now)
                and link.replaced_at is None
                and link.revoked_at is None
            ),
            None,
        )
        # 即使链接已撤销/过期也保留历史条目（管理凭证仍可重新生成链接）；优先使用有效链接令牌
        fallback_link = next((link for link in links if link.token_plain), None)
        chosen = live_link or fallback_link
        if chosen is None or not chosen.token_plain:
            continue
        content = report.content_json or {}
        subject = content.get("subject") or {}
        competitors = content.get("competitors") or []
        items.append(
            {
                "report_id": report.id,
                "title": f"{subject.get('name', '未命名产品')} 竞品分析报告",
                "product_name": subject.get("name") or "",
                "competitor_names": [c.get("name", "") for c in competitors if isinstance(c, dict)],
                "created_at": report.created_at,
                "expires_at": chosen.expires_at,
                "access_token": chosen.token_plain,
                "link_active": live_link is not None,
                "schema_version": report.schema_version,
            }
        )
    return items


async def cancel_job(session: AsyncSession, job: AnalysisJob) -> str:
    """返回取消后的状态。终态任务幂等返回当前状态；queued 立即 cancelled；running 等 worker 收尾。"""
    if job.status in TERMINAL_STATUSES:
        return job.status

    now = datetime.now(timezone.utc)
    if job.status == "queued":
        job.cancel_requested_at = now
        job.status = "cancelled"
        job.finished_at = now
        await add_job_event(
            session,
            job.id,
            "error",
            {
                "status": "cancelled",
                "code": "CANCELLED",
                "stage": job.stage,
                "message": "任务已取消",
            },
        )
        await session.commit()
        return job.status

    # running：记录取消请求，由 worker 在工具/阶段边界（≤10s）转入 cancelled
    if job.cancel_requested_at is None:
        job.cancel_requested_at = now
        await session.commit()
    return job.status


async def lookup_report_by_access_token(
    session: AsyncSession, access_token: str
) -> Report:
    now = datetime.now(timezone.utc)
    token_hash = token_service.hash_token(access_token)
    link = await session.scalar(
        select(ReportLink).where(
            ReportLink.token_hash == token_hash, ReportLink.kind == "access"
        )
    )
    if link is None:
        raise AppError(ErrorCode.REPORT_NOT_FOUND, "报告不存在或链接无效", status_code=404)

    report = await session.get(Report, link.report_id)
    if report is None or report.status != "active":
        raise AppError(ErrorCode.REPORT_NOT_FOUND, "报告不存在或已删除", status_code=404)

    expired = link.expires_at is not None and _naive_utc(link.expires_at) <= now
    if link.revoked_at is not None or link.replaced_at is not None or expired:
        raise AppError(
            ErrorCode.SHARE_LINK_EXPIRED, "报告链接已失效或已过期", status_code=410
        )
    return report


def _naive_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def job_progress_summary(job: AnalysisJob) -> dict[str, Any]:
    return dict(job.progress_json or {})
