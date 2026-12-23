"""限流与配额（设计文档 §8.2，AC-029 / AC-030）。

- 会话并发：同一匿名会话同时处于 queued/running 的任务数上限 SESSION_CONCURRENCY（默认 2）；
- IP 每日：同一 IP 哈希每日可创建任务数上限 RATE_LIMIT_DAILY_PER_IP（默认 3）。
  计数在任务进入 queued 时 +1（取消/失败不返还，防止刷量；Q-9 可调）。
"""

from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.errors import AppError, ErrorCode
from app.models import AnalysisJob, IpDailyUsage
from app.utils.ids import uuid7

ACTIVE_JOB_STATUSES = ("queued", "running")


def _usage_date() -> date:
    return datetime.now(timezone.utc).date()


async def enforce_job_limits(
    session: AsyncSession,
    *,
    session_id: str,
    ip_hash: str,
    settings: Settings,
) -> None:
    """在当前事务内校验限流并预占一次每日配额（随事务提交/回滚）。

    超限时抛出 AppError（429）。调用方应先完成幂等查重，避免重复提交消耗配额。
    """
    active_count = await session.scalar(
        select(func.count())
        .select_from(AnalysisJob)
        .where(
            AnalysisJob.session_id == session_id,
            AnalysisJob.status.in_(ACTIVE_JOB_STATUSES),
        )
    )
    if int(active_count or 0) >= settings.session_concurrency:
        raise AppError(
            ErrorCode.JOB_LIMIT_REACHED,
            "同时运行的任务数已达上限，请等待已有任务完成或取消后再试",
            status_code=429,
            details={"limit": settings.session_concurrency},
            headers={"Retry-After": "30"},
        )

    today = _usage_date()
    usage = await session.scalar(
        select(IpDailyUsage).where(
            IpDailyUsage.ip_hash == ip_hash, IpDailyUsage.usage_date == today
        )
    )
    if usage is None:
        session.add(
            IpDailyUsage(id=uuid7(), ip_hash=ip_hash, usage_date=today, generated_count=1)
        )
    elif usage.generated_count >= settings.rate_limit_daily_per_ip:
        raise AppError(
            ErrorCode.DAILY_LIMIT_REACHED,
            f"今日生成次数已达上限（{settings.rate_limit_daily_per_ip} 份/天），请明天再试",
            status_code=429,
            details={"limit": settings.rate_limit_daily_per_ip},
            headers={"Retry-After": "3600"},
        )
    else:
        usage.generated_count += 1
    await session.flush()
