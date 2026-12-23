"""Pipeline Orchestrator：collect → extract → synthesize → persist（设计文档 §6）。"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime, timedelta, timezone

import httpx
from pydantic import ValidationError
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.llm.client import LLMService
from app.llm.prompts import load_prompt
from app.llm.providers.deepseek import LLMError
from app.llm.schemas import ReportNarrative
from app.models import AnalysisJob
from app.observability import get_logger
from app.pipeline.collect import (
    build_scopes,
    collect_stage,
    labels_from_collected,
    load_source_documents,
)
from app.pipeline.confidence import SourceMeta
from app.pipeline.custom_dims import extract_custom_dimensions
from app.pipeline.extract import extract_stage
from app.pipeline.labels import assign_source_labels
from app.pipeline.persist import persist_report
from app.pipeline.synthesize import build_narrative_context, build_report_content
from app.pipeline.verifier import verify_report
from app.schemas.report_v1 import ReportContentV1
from app.services.cost import record_job_cost
from app.services.events import add_job_event
from app.tools.cache import SourceCacheStore
from app.tools.context import BudgetState, ToolContext
from app.tools.registry import ToolRegistry
from app.utils.ids import uuid7

logger = get_logger("app.pipeline.orchestrator")

CANCELLED_EVENT_MESSAGE = "任务已取消"
NARRATIVE_ATTEMPTS = 2
MIN_OPPORTUNITIES = 3


class JobTerminated(Exception):
    """任务已被置为终态（取消/超时），流水线应立即停止。"""


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


class JobOrchestrator:
    def __init__(
        self,
        settings: Settings,
        sessionmaker: async_sessionmaker[AsyncSession],
        registry: ToolRegistry,
        llm: LLMService,
    ) -> None:
        self._settings = settings
        self._sessionmaker = sessionmaker
        self._registry = registry
        self._llm = llm

    # ------------------------------------------------------------------ 生命周期
    async def run_job(self, job_id: str) -> None:
        async with self._sessionmaker() as session:
            job = await session.get(AnalysisJob, job_id)
            if job is None or job.status != "running":
                return
            product_json = dict(job.product_json)
            competitors_json = list(job.competitors_json)
            options = dict(job.options_json or {})
            session_id = job.session_id
            started_at = _as_utc(job.started_at or datetime.now(timezone.utc))

        disabled_dims = {str(dim) for dim in (options.get("disabled_dimensions") or [])}
        custom_dims = list(options.get("custom_dimensions") or [])
        extra_urls = list(options.get("extra_urls") or [])
        skip_source_types = {
            source_type
            for source_type in ("reviews", "social")
            if source_type in disabled_dims
        }
        skip_groups = {
            group for group in ("features", "reviews", "social") if group in disabled_dims
        }

        ctx = ToolContext(
            job_id=job_id,
            session_id=session_id,
            deadline=(started_at + timedelta(seconds=self._settings.job_timeout_s)).timestamp(),
            budget=BudgetState(limit_usd=self._settings.max_job_cost_usd),
            force_refresh=bool(options.get("force_refresh", False)),
            cache=SourceCacheStore(self._sessionmaker),
        )

        stage = "collect"
        async with httpx.AsyncClient(follow_redirects=False) as http:
            ctx.http = http
            watcher = asyncio.create_task(self._watch_cancel(job_id, ctx))
            heartbeat = asyncio.create_task(self._heartbeat(job_id))
            try:
                scopes = build_scopes(product_json, competitors_json)
                scope_order = [scope.key for scope in scopes]

                stage = "collect"
                await self._emit_stage(job_id, stage)
                await self._check_control(job_id, ctx, stage)
                collected = await collect_stage(
                    sessionmaker=self._sessionmaker,
                    job_id=job_id,
                    scopes=scopes,
                    registry=self._registry,
                    ctx=ctx,
                    skip_source_types=skip_source_types,
                    extra_urls=extra_urls,
                )
                labels = assign_source_labels(labels_from_collected(collected), scope_order)
                await self._check_control(job_id, ctx, stage)

                stage = "extract"
                await self._emit_stage(job_id, stage)
                await self._check_control(job_id, ctx, stage)
                extraction = await extract_stage(
                    sessionmaker=self._sessionmaker,
                    job_id=job_id,
                    scopes=scopes,
                    collected=collected,
                    labels=labels,
                    llm=self._llm,
                    settings=self._settings,
                    ctx=ctx,
                    skip_groups=skip_groups,
                )
                custom_items: list[dict] = []
                if custom_dims:
                    custom_items = await extract_custom_dimensions(
                        sessionmaker=self._sessionmaker,
                        job_id=job_id,
                        scopes=scopes,
                        collected=collected,
                        labels=labels,
                        custom_dimensions=custom_dims,
                        llm=self._llm,
                        settings=self._settings,
                        budget=ctx.budget,
                    )
                await self._check_control(job_id, ctx, stage)

                stage = "synthesize"
                await self._emit_stage(job_id, stage)
                await self._check_control(job_id, ctx, stage)
                source_rows = await load_source_documents(self._sessionmaker, job_id)
                source_meta = self._source_meta(source_rows, labels)
                report_id = uuid7()
                generated_at = datetime.now(timezone.utc)
                language = str(options.get("language") or "zh")

                context_text = build_narrative_context(
                    scope_names={scope.key: scope.name for scope in scopes},
                    source_rows=source_rows,
                    labels=labels,
                    extraction=extraction,
                )
                verified_content: ReportContentV1 | None = None
                last_error: Exception | None = None
                for attempt in range(NARRATIVE_ATTEMPTS):
                    await self._check_control(job_id, ctx, stage)
                    try:
                        narrative = await self._llm.structured(
                            ReportNarrative,
                            load_prompt("synthesize_narrative"),
                            context_text,
                            purpose="synthesize_narrative",
                            budget=ctx.budget,
                        )
                        candidate_content = build_report_content(
                            report_id=report_id,
                            generated_at=generated_at,
                            language=language,
                            product_json=product_json,
                            competitors_json=competitors_json,
                            source_rows=source_rows,
                            labels=labels,
                            extraction=extraction,
                            narrative=narrative,
                            custom_dimensions=custom_items or None,
                            disabled_dimensions=disabled_dims,
                        )
                        verified, stats = verify_report(candidate_content, source_meta)
                    except (ValidationError, LLMError) as exc:
                        last_error = exc
                        logger.warning(
                            "narrative_attempt_failed",
                            job_id=job_id,
                            attempt=attempt + 1,
                            exc_type=type(exc).__name__,
                        )
                        continue

                    verified_content = verified
                    opportunities = verified.sections.opportunities or []
                    opportunities_ok = (
                        "opportunities" in disabled_dims
                        or len(opportunities) >= MIN_OPPORTUNITIES
                    )
                    if verified.sections.overview is not None and opportunities_ok:
                        logger.info(
                            "narrative_verified",
                            job_id=job_id,
                            attempt=attempt + 1,
                            dropped_claims=stats.dropped_claims,
                            removed_urls=stats.removed_urls,
                            opportunities=len(opportunities),
                        )
                        break
                    context_text += (
                        "\n\n上一次输出经校验后总览缺失或有效机会不足 3 条，"
                        "请重新输出完整 JSON：opportunities 必须 3–5 条，且每条至少引用一个可用的来源编号（不能引用 DATA）。"
                    )

                if verified_content is None:
                    logger.warning(
                        "report_schema_invalid",
                        job_id=job_id,
                        exc_type=type(last_error).__name__ if last_error else None,
                    )
                    await self._finish(
                        job_id,
                        "failed",
                        error_code="ERR_REPORT_SCHEMA_INVALID",
                        error_detail={"stage": stage},
                    )
                    return

                gap = (
                    any(doc.draft.status != "ok" for doc in collected)
                    or extraction.any_failed
                )
                terminal_status = "partial_success" if gap else "succeeded"

                await self._check_control(job_id, ctx, stage)
                stage = "persist"
                await self._emit_stage(job_id, stage)
                await self._check_control(job_id, ctx, stage)
                await persist_report(
                    sessionmaker=self._sessionmaker,
                    settings=self._settings,
                    job_id=job_id,
                    session_id=session_id,
                    report_content=verified_content,
                    terminal_status=terminal_status,
                )
                logger.info("job_finished", job_id=job_id, status=terminal_status)
            except JobTerminated:
                return
            except Exception as exc:  # noqa: BLE001 — 未预期错误落库为 failed，不泄漏细节
                logger.exception("job_failed", job_id=job_id, stage=stage)
                await self._finish(
                    job_id,
                    "failed",
                    error_code="ERR_JOB_FAILED",
                    error_detail={"stage": stage, "reason": type(exc).__name__},
                )
            finally:
                for task in (watcher, heartbeat):
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
                with contextlib.suppress(Exception):
                    await record_job_cost(
                        self._sessionmaker, job_id=job_id, cost_usd=ctx.budget.spent_usd
                    )

    # ------------------------------------------------------------------ 控制面
    @staticmethod
    def _source_meta(rows, labels: dict[str, str]) -> dict[str, SourceMeta]:
        meta: dict[str, SourceMeta] = {}
        for row in rows:
            label = labels.get(row.id)
            if label and row.status in ("ok", "partial"):
                meta[label] = SourceMeta(
                    id=label,
                    source_type=row.source_type,
                    status=row.status,
                    url=row.url or "",
                )
        return meta

    async def _heartbeat(self, job_id: str) -> None:
        """运行期间每 10s 续租（设计文档 §6.7，NFR-O2）。"""
        while True:
            await asyncio.sleep(10.0)
            try:
                async with self._sessionmaker() as session:
                    await session.execute(
                        update(AnalysisJob)
                        .where(AnalysisJob.id == job_id, AnalysisJob.status == "running")
                        .values(
                            lease_expires_at=datetime.now(timezone.utc) + timedelta(seconds=30)
                        )
                    )
                    await session.commit()
            except Exception:  # noqa: BLE001 — 续租失败不终止任务，租约到期由恢复逻辑兜底
                logger.warning("lease_heartbeat_failed", job_id=job_id)

    async def _watch_cancel(self, job_id: str, ctx: ToolContext) -> None:
        """轮询 cancel_requested_at，及时设置 cancel_event 让工具边界快速退出。"""
        while True:
            await asyncio.sleep(1.0)
            async with self._sessionmaker() as session:
                job = await session.get(AnalysisJob, job_id)
                if job is None or job.status not in ("queued", "running"):
                    return
                if job.cancel_requested_at is not None:
                    ctx.cancel_event.set()
                    return

    async def _check_control(self, job_id: str, ctx: ToolContext, stage: str) -> None:
        async with self._sessionmaker() as session:
            job = await session.get(AnalysisJob, job_id)
            cancel_requested = job is not None and job.cancel_requested_at is not None
        if cancel_requested or ctx.is_cancelled():
            await self._finish(job_id, "cancelled")
            raise JobTerminated
        if ctx.is_expired():
            await self._finish(
                job_id,
                "failed",
                error_code="ERR_JOB_TIMEOUT",
                error_detail={"stage": stage},
            )
            raise JobTerminated

    async def _emit_stage(self, job_id: str, stage: str) -> None:
        async with self._sessionmaker() as session:
            job = await session.get(AnalysisJob, job_id)
            if job is not None:
                job.stage = stage
                snapshot = dict(job.progress_json or {})
                snapshot["stage"] = stage
                job.progress_json = snapshot
            await add_job_event(session, job_id, "stage", {"stage": stage})
            await session.commit()

    async def _finish(
        self,
        job_id: str,
        status: str,
        *,
        error_code: str | None = None,
        error_detail: dict | None = None,
    ) -> None:
        async with self._sessionmaker() as session:
            job = await session.get(AnalysisJob, job_id)
            if job is None or job.status not in ("queued", "running"):
                return
            job.status = status
            job.error_code = error_code
            job.error_detail_json = error_detail
            job.finished_at = datetime.now(timezone.utc)
            job.lease_expires_at = None
            snapshot = dict(job.progress_json or {})
            snapshot["stage"] = job.stage
            job.progress_json = snapshot
            if status in ("failed", "cancelled"):
                await add_job_event(
                    session,
                    job_id,
                    "error",
                    {
                        "status": status,
                        "code": error_code or "CANCELLED",
                        "stage": job.stage,
                        "message": CANCELLED_EVENT_MESSAGE if status == "cancelled" else "任务失败",
                    },
                )
            await session.commit()
        logger.info("job_terminal", job_id=job_id, status=status, error_code=error_code)
