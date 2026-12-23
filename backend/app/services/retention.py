"""留存与清理（设计文档 §8.5，NFR-O3）。

- 过期报告（reports.expires_at < now）：标记 deleted、清空 content_json、撤销全部链接、清空采集片段；
- 过期 source_cache 行删除；
- 超过保留期的 source_documents 行删除；
- 每日一次；本地用进程内定时器，生产可用 `python -m app.services.retention`。

运行：`python -m app.services.retention`（读取 backend/.env）。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, get_settings
from app.models import Report, ReportLink, SourceCache, SourceDocument
from app.observability import configure_logging, get_logger

logger = get_logger("app.services.retention")


async def run_retention_cleanup(
    sessionmaker: async_sessionmaker[AsyncSession], settings: Settings
) -> dict[str, int]:
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=settings.report_retention_days)
    counts = {"reports_expired": 0, "links_revoked": 0, "cache_deleted": 0, "documents_deleted": 0}

    async with sessionmaker() as session:
        expired_reports = list(
            await session.scalars(
                select(Report).where(
                    Report.status == "active",
                    Report.expires_at.is_not(None),
                    Report.expires_at < now,
                )
            )
        )
        for report in expired_reports:
            report.status = "deleted"
            report.deleted_at = now
            report.content_json = None
            result = await session.execute(
                update(ReportLink)
                .where(ReportLink.report_id == report.id, ReportLink.revoked_at.is_(None))
                .values(revoked_at=now)
                .execution_options(synchronize_session=False)
            )
            counts["links_revoked"] += int(result.rowcount or 0)
            await session.execute(
                update(SourceDocument)
                .where(SourceDocument.job_id == report.job_id)
                .values(snippet=None)
                .execution_options(synchronize_session=False)
            )
            counts["reports_expired"] += 1

        result = await session.execute(
            delete(SourceCache)
            .where(SourceCache.expires_at < now)
            .execution_options(synchronize_session=False)
        )
        counts["cache_deleted"] = int(result.rowcount or 0)

        result = await session.execute(
            delete(SourceDocument)
            .where(SourceDocument.created_at < cutoff)
            .execution_options(synchronize_session=False)
        )
        counts["documents_deleted"] = int(result.rowcount or 0)

        await session.commit()

    logger.info("retention_cleanup_done", **counts)
    return counts


async def run_retention_forever(
    sessionmaker: async_sessionmaker[AsyncSession],
    settings: Settings,
    stop_event: asyncio.Event,
    interval_s: float = 24 * 3600,
) -> None:
    while not stop_event.is_set():
        try:
            await run_retention_cleanup(sessionmaker, settings)
        except Exception:  # noqa: BLE001 — 清理失败不退出循环
            logger.exception("retention_cleanup_failed")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_s)
        except asyncio.TimeoutError:
            pass


async def _cli() -> None:
    from app.db import create_engine_and_sessionmaker

    configure_logging()
    settings = get_settings()
    engine, sessionmaker = create_engine_and_sessionmaker(settings)
    try:
        counts = await run_retention_cleanup(sessionmaker, settings)
        print(counts)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(_cli())
