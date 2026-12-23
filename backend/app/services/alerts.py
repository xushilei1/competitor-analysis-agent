"""简单告警规则（设计文档 §13）：来源成功率、任务失败率、单报告成本、队列积压。

告警以结构化日志 `alert_triggered` 输出，并随 /metrics 响应返回当前触发项。
"""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import AnalysisJob, CostEvent, SourceDocument
from app.observability import get_logger

logger = get_logger("app.services.alerts")


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


async def evaluate_alerts(
    sessionmaker: async_sessionmaker[AsyncSession], settings: Settings
) -> list[dict]:
    now = datetime.now(timezone.utc)
    window_start = now - timedelta(minutes=settings.alert_window_minutes)
    alerts: list[dict] = []

    async with sessionmaker() as session:
        docs = list(
            await session.scalars(
                select(SourceDocument).where(SourceDocument.created_at >= window_start)
            )
        )
        jobs = list(
            await session.scalars(
                select(AnalysisJob).where(AnalysisJob.created_at >= window_start)
            )
        )
        all_jobs = list(await session.scalars(select(AnalysisJob)))
        cost_events = list(
            await session.scalars(select(CostEvent).where(CostEvent.created_at >= window_start))
        )

    # 1) 来源成功率（按 source_type，窗口内样本数 >= min_samples）
    # 结构性不可用（no_data：搜索无结果；NO_TOKEN：平台凭证未配置）不计入分母，避免长期误报
    totals: Counter[str] = Counter()
    oks: Counter[str] = Counter()
    for doc in docs:
        if doc.status == "no_data" or doc.error_code == "NO_TOKEN":
            continue
        totals[doc.source_type] += 1
        if doc.status == "ok":
            oks[doc.source_type] += 1
    for source_type, total in totals.items():
        if total < settings.alert_min_samples:
            continue
        rate = oks[source_type] / total
        if rate < settings.alert_source_success_rate_min:
            alerts.append(
                {
                    "rule": "source_success_rate_low",
                    "source_type": source_type,
                    "success_rate": round(rate, 3),
                    "samples": total,
                }
            )

    # 2) 任务失败率突增（窗口内已结束任务）
    finished = [
        job
        for job in jobs
        if job.finished_at is not None
        and job.status in ("succeeded", "partial_success", "failed", "cancelled")
    ]
    if len(finished) >= settings.alert_min_samples:
        failed = sum(1 for job in finished if job.status in ("failed", "cancelled"))
        rate = failed / len(finished)
        if rate > settings.alert_failure_rate_max:
            alerts.append(
                {
                    "rule": "job_failure_rate_high",
                    "failure_rate": round(rate, 3),
                    "samples": len(finished),
                }
            )

    # 3) 单报告成本超上限（窗口内按 job 汇总）
    by_job: dict[str, float] = {}
    for event in cost_events:
        if event.job_id:
            by_job[event.job_id] = by_job.get(event.job_id, 0.0) + float(event.cost_usd)
    for job_id, cost in by_job.items():
        if cost > settings.max_job_cost_usd:
            alerts.append(
                {
                    "rule": "job_cost_over_limit",
                    "job_id": job_id,
                    "cost_usd": round(cost, 4),
                    "limit_usd": settings.max_job_cost_usd,
                }
            )

    # 4) 队列积压
    queued_total = sum(1 for job in all_jobs if job.status == "queued")
    if queued_total > settings.alert_queue_depth_max:
        alerts.append(
            {
                "rule": "queue_backlog",
                "queue_depth": queued_total,
                "limit": settings.alert_queue_depth_max,
            }
        )

    for alert in alerts:
        logger.warning("alert_triggered", **alert)
    return alerts


async def run_alert_loop(
    sessionmaker: async_sessionmaker[AsyncSession],
    settings: Settings,
    stop_event: asyncio.Event,
    interval_s: float = 60.0,
) -> None:
    while not stop_event.is_set():
        try:
            await evaluate_alerts(sessionmaker, settings)
        except Exception:  # noqa: BLE001 — 告警循环不退出
            logger.exception("alert_evaluation_failed")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_s)
        except asyncio.TimeoutError:
            pass
