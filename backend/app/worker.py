"""Worker：认领 queued 任务并执行流水线（inline 模式下由 API 进程内 asyncio 循环驱动）。

租约与恢复（设计文档 §6.7，NFR-O2）：
- 认领时写 lease_expires_at = now + 30s，运行期间由 orchestrator 续租；
- 进程崩溃后租约过期的 running 任务会被其他 worker 重新认领：
  清理该任务未完成的中间结果（source_documents / extraction_records）后从头重跑，
  已完成的报告不受影响（报告只在 persist 阶段一次性写入）。
- 如果过期任务已请求取消（cancel_requested_at），直接置为 cancelled。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import AnalysisJob, ExtractionRecord, SourceDocument
from app.observability import get_logger
from app.pipeline.orchestrator import JobOrchestrator
from app.services.events import add_job_event

logger = get_logger("app.worker")

LEASE_SECONDS = 30
DEFAULT_POLL_INTERVAL_S = 1.0


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


async def claim_next_job(sessionmaker: async_sessionmaker[AsyncSession]) -> str | None:
    """原子认领最早的可执行任务（queued 或租约过期的 running）。"""
    now = datetime.now(timezone.utc)
    async with sessionmaker() as session:
        candidates = list(
            await session.scalars(
                select(AnalysisJob)
                .where(
                    or_(
                        AnalysisJob.status == "queued",
                        (AnalysisJob.status == "running")
                        & (
                            AnalysisJob.lease_expires_at.is_(None)
                            | (AnalysisJob.lease_expires_at < now)
                        ),
                    )
                )
                .order_by(AnalysisJob.created_at)
                .limit(5)
            )
        )

        for job in candidates:
            if job.status == "queued":
                result = await session.execute(
                    update(AnalysisJob)
                    .where(AnalysisJob.id == job.id, AnalysisJob.status == "queued")
                    .execution_options(synchronize_session=False)
                    .values(
                        status="running",
                        stage="collect",
                        started_at=now,
                        lease_expires_at=now + timedelta(seconds=LEASE_SECONDS),
                    )
                )
                if result.rowcount == 1:
                    await session.commit()
                    return job.id
                await session.rollback()
                continue

            # running 且租约过期：恢复处理
            if job.cancel_requested_at is not None:
                job.status = "cancelled"
                job.finished_at = now
                job.lease_expires_at = None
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
                continue

            # 清理未完成的中间结果，准备从头重跑（报告仅在 persist 阶段写入，不受影响）
            await session.execute(
                delete(SourceDocument)
                .where(SourceDocument.job_id == job.id)
                .execution_options(synchronize_session=False)
            )
            await session.execute(
                delete(ExtractionRecord)
                .where(ExtractionRecord.job_id == job.id)
                .execution_options(synchronize_session=False)
            )
            result = await session.execute(
                update(AnalysisJob)
                .execution_options(synchronize_session=False)
                .where(
                    AnalysisJob.id == job.id,
                    AnalysisJob.status == "running",
                    or_(
                        AnalysisJob.lease_expires_at.is_(None),
                        AnalysisJob.lease_expires_at < now,
                    ),
                )
                .values(
                    stage="collect",
                    started_at=now,
                    lease_expires_at=now + timedelta(seconds=LEASE_SECONDS),
                    progress_json=None,
                )
            )
            if result.rowcount == 1:
                await session.commit()
                logger.info("job_recovered_from_expired_lease", job_id=job.id)
                return job.id
            await session.rollback()

    return None


async def run_worker_forever(
    sessionmaker: async_sessionmaker[AsyncSession],
    orchestrator: JobOrchestrator,
    stop_event: asyncio.Event,
    poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
) -> None:
    logger.info("worker_started")
    while not stop_event.is_set():
        try:
            job_id = await claim_next_job(sessionmaker)
            if job_id is not None:
                logger.info("job_claimed", job_id=job_id)
                await orchestrator.run_job(job_id)
                continue
        except Exception:  # noqa: BLE001 — worker 循环不因单次错误退出
            logger.exception("worker_loop_error")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=poll_interval_s)
        except asyncio.TimeoutError:
            pass
    logger.info("worker_stopped")
