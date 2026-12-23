"""成本记录（cost_events，设计文档 §6.8 / §13）。"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import CostEvent
from app.utils.ids import uuid7


def estimate_llm_cost(settings: Settings, input_tokens: int, output_tokens: int) -> float:
    """按配置的每百万 token 单价估算单次模型调用成本（USD；未计缓存折扣）。"""
    cost = (
        max(input_tokens, 0) / 1_000_000 * settings.llm_price_input_per_m_usd
        + max(output_tokens, 0) / 1_000_000 * settings.llm_price_output_per_m_usd
    )
    return round(cost, 6)


async def record_job_cost(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    job_id: str,
    cost_usd: float,
    provider: str = "job_total",
    kind: str = "estimated",
    units: float = 1.0,
) -> None:
    """记录任务成本事件（不做成本上限内判定，调用方已通过预算护栏约束）。"""
    if cost_usd <= 0:
        return
    async with sessionmaker() as session:
        session.add(
            CostEvent(
                id=uuid7(),
                job_id=job_id,
                provider=provider,
                kind=kind,
                units=units,
                cost_usd=round(cost_usd, 6),
            )
        )
        await session.commit()
