"""运行指标聚合（设计文档 §13）：任务状态、来源成功率、耗时、成本、队列深度。"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import AnalysisJob, CostEvent, SourceDocument


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * pct))))
    return round(ordered[index], 3)


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


async def collect_metrics(
    sessionmaker: async_sessionmaker[AsyncSession], settings: Settings
) -> dict:
    now = datetime.now(timezone.utc)
    async with sessionmaker() as session:
        jobs = list(await session.scalars(select(AnalysisJob)))
        docs = list(await session.scalars(select(SourceDocument)))
        costs = list(await session.scalars(select(CostEvent)))

    status_counts = Counter(job.status for job in jobs)
    queued = [job for job in jobs if job.status == "queued"]
    oldest_wait = 0.0
    if queued:
        oldest = min(_as_utc(job.created_at) for job in queued)
        oldest_wait = round(max(0.0, (now - oldest).total_seconds()), 1)

    durations: list[float] = []
    terminal_statuses = {"succeeded", "partial_success", "failed", "cancelled"}
    finished_count = 0
    failed_count = 0
    for job in jobs:
        if job.finished_at is None or job.status not in terminal_statuses:
            continue
        finished_count += 1
        if job.status in ("failed", "cancelled"):
            failed_count += 1
        if job.started_at is not None:
            duration = (_as_utc(job.finished_at) - _as_utc(job.started_at)).total_seconds()
            durations.append(max(0.0, duration))

    source_counts: dict[str, dict[str, int]] = {}
    error_codes: Counter[str] = Counter()
    for doc in docs:
        bucket = source_counts.setdefault(doc.source_type, {})
        bucket[doc.status] = bucket.get(doc.status, 0) + 1
        if doc.error_code:
            error_codes[doc.error_code] += 1

    success_rates: dict[str, float] = {}
    for source_type, bucket in source_counts.items():
        total = sum(bucket.values())
        if total:
            success_rates[source_type] = round(bucket.get("ok", 0) / total, 3)

    cost_by_job: dict[str, float] = {}
    for event in costs:
        if event.job_id:
            cost_by_job[event.job_id] = cost_by_job.get(event.job_id, 0.0) + float(event.cost_usd)
    job_costs = list(cost_by_job.values())

    return {
        "generated_at": now.isoformat(),
        "jobs": {
            "by_status": dict(status_counts),
            "total": len(jobs),
            "queue_depth": len(queued),
            "oldest_queued_age_s": oldest_wait,
            "finished": finished_count,
            "failure_rate": round(failed_count / finished_count, 3) if finished_count else 0.0,
            "duration_s": {
                "avg": round(sum(durations) / len(durations), 3) if durations else 0.0,
                "p50": _percentile(durations, 0.5),
                "p95": _percentile(durations, 0.95),
            },
        },
        "sources": {
            "by_source_type_status": source_counts,
            "success_rate": success_rates,
            "error_codes": dict(error_codes),
        },
        "costs": {
            "events": len(costs),
            "total_usd": round(sum(float(c.cost_usd) for c in costs), 6),
            "avg_job_usd": round(sum(job_costs) / len(job_costs), 6) if job_costs else 0.0,
            "max_job_usd": round(max(job_costs), 6) if job_costs else 0.0,
            "max_job_cost_limit_usd": settings.max_job_cost_usd,
        },
    }
