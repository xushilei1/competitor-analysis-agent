"""任务事件写入（job_events，SSE 回放来源；设计文档 §7 / §9）。"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import JobEvent
from app.utils.ids import uuid7


async def add_job_event(
    session: AsyncSession, job_id: str, event_type: str, payload: dict
) -> JobEvent:
    """在调用方事务内追加事件；seq 由 (job_id) 当前最大值 +1 得到。"""
    current_max = await session.scalar(
        select(func.coalesce(func.max(JobEvent.seq), 0)).where(JobEvent.job_id == job_id)
    )
    event = JobEvent(
        id=uuid7(),
        job_id=job_id,
        seq=int(current_max or 0) + 1,
        event_type=event_type,
        payload_json=payload,
    )
    session.add(event)
    await session.flush()
    return event
