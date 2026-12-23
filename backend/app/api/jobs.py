"""任务接口：创建 / 查询 / 取消 / SSE（设计文档 §9）。"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, AsyncIterator

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_anon_session_id, get_client_ip, get_session, get_settings_dep
from app.config import Settings
from app.errors import AppError, ErrorCode
from app.models import AnalysisJob, JobEvent
from app.schemas.jobs import (
    CancelResponse,
    JobCreateRequest,
    JobCreateResponse,
    JobErrorOut,
    JobStatusResponse,
    SUCCESS_STATUSES,
    TERMINAL_STATUSES,
    progress_from_json,
)
from app.services import jobs as job_service
from app.services.ip import hash_ip

router = APIRouter(prefix="/api/v1", tags=["jobs"])

SSE_HEARTBEAT_S = 15.0
SSE_POLL_S = 0.5


def _status_response(
    job: AnalysisJob,
    report_access_token: str | None,
    manage_token: str | None = None,
    report_id: str | None = None,
) -> JobStatusResponse:
    error: JobErrorOut | None = None
    if job.status in ("failed", "cancelled"):
        detail = job.error_detail_json or {}
        error = JobErrorOut(
            code=job.error_code or ("CANCELLED" if job.status == "cancelled" else "ERR_JOB_FAILED"),
            message="任务已取消" if job.status == "cancelled" else "任务失败",
            stage=detail.get("stage") or job.stage,
        )
    is_success = job.status in SUCCESS_STATUSES
    return JobStatusResponse(
        status=job.status,
        stage=job.stage,
        progress=progress_from_json(job.progress_json),
        error=error,
        report_access_token=report_access_token if is_success else None,
        manage_token=manage_token if is_success else None,
        report_id=report_id if is_success else None,
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
    )


@router.post("/jobs", status_code=201, response_model=JobCreateResponse)
async def create_job(
    payload: JobCreateRequest,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings_dep),
) -> JobCreateResponse:
    session_owner = get_anon_session_id(request)
    ip = get_client_ip(request)
    job, job_token, duplicate = await job_service.create_job(
        session,
        session_id=session_owner,
        ip_hash=hash_ip(ip, settings.ip_hash_salt),
        payload=payload,
        idempotency_key=idempotency_key,
        settings=settings,
    )
    if duplicate:
        return JobCreateResponse(job_token=None, status=job.status, duplicate=True)
    return JobCreateResponse(job_token=job_token, status=job.status, duplicate=False)


@router.get("/jobs/{job_token}", response_model=JobStatusResponse)
async def get_job(
    job_token: str,
    session: AsyncSession = Depends(get_session),
) -> JobStatusResponse:
    job = await job_service.find_job_by_token(session, job_token)
    if job is None:
        raise AppError(ErrorCode.NOT_FOUND, "任务不存在", status_code=404)
    report_id: str | None = None
    access_token: str | None = None
    manage_token: str | None = None
    if job.status in SUCCESS_STATUSES:
        report_id, access_token, manage_token = await job_service.get_active_report_tokens(
            session, job.id
        )
    return _status_response(job, access_token, manage_token, report_id)


@router.post("/jobs/{job_token}/cancel", response_model=CancelResponse)
async def cancel_job(
    job_token: str,
    session: AsyncSession = Depends(get_session),
) -> CancelResponse:
    job = await job_service.find_job_by_token(session, job_token)
    if job is None:
        raise AppError(ErrorCode.NOT_FOUND, "任务不存在", status_code=404)
    status = await job_service.cancel_job(session, job)
    return CancelResponse(status=status)


@router.get("/jobs/{job_token}/events")
async def job_events(
    job_token: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> StreamingResponse:
    job = await job_service.find_job_by_token(session, job_token)
    if job is None:
        raise AppError(ErrorCode.NOT_FOUND, "任务不存在", status_code=404)
    job_id = job.id

    last_event_id = request.headers.get("last-event-id")
    last_seq = 0
    if last_event_id and last_event_id.strip().isdigit():
        last_seq = int(last_event_id.strip())

    sessionmaker = request.app.state.sessionmaker

    async def stream() -> AsyncIterator[str]:
        nonlocal last_seq
        last_sent = time.monotonic()
        while True:
            if await request.is_disconnected():
                return
            terminal = False
            async with sessionmaker() as s:
                events = list(
                    await s.scalars(
                        select(JobEvent)
                        .where(JobEvent.job_id == job_id, JobEvent.seq > last_seq)
                        .order_by(JobEvent.seq)
                    )
                )
                current = await s.get(AnalysisJob, job_id)
                terminal = current is None or current.status in TERMINAL_STATUSES
            for event in events:
                last_seq = max(last_seq, event.seq)
                payload: Any = event.payload_json
                yield (
                    f"id: {event.seq}\n"
                    f"event: {event.event_type}\n"
                    f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                )
                last_sent = time.monotonic()
            if terminal:
                return
            if time.monotonic() - last_sent >= SSE_HEARTBEAT_S:
                yield ": ping\n\n"
                last_sent = time.monotonic()
            await asyncio.sleep(SSE_POLL_S)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
