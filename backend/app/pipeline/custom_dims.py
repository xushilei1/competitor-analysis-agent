"""自定义分析维度抽取（FR-016 / AC-036）。

- 最多 3 个自定义维度（自然语言描述 + 期望字段）；
- 从本次任务全部已采集来源抽取，结论同样遵守引用要求；
- 无法从已采集数据回答时明确返回 data_sufficient=false（"数据不足"），禁止编造。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.adapters.base import ScopeTarget
from app.config import Settings
from app.llm.client import LLMService
from app.llm.injection import wrap_untrusted
from app.llm.prompts import PROMPT_VERSION, load_prompt
from app.llm.providers.deepseek import LLMError
from app.llm.schemas import CustomDimensionExtraction
from app.models import AnalysisJob, ExtractionRecord
from app.observability import get_logger
from app.pipeline.collect import CollectedDoc
from app.services.events import add_job_event
from app.utils.ids import uuid7

logger = get_logger("app.pipeline.custom_dims")

MAX_SOURCE_CHARS = 30_000
LLM_TIMEOUT_S = 90
INSUFFICIENT_NOTE = "数据不足：已采集来源中未找到可支撑该维度的信息"


def _iso(value: datetime | None) -> str:
    value = value or datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def build_dimension_content(docs: list[CollectedDoc], labels: dict[str, str]) -> tuple[str, set[str]]:
    blocks: list[str] = []
    valid_ids: set[str] = set()
    for doc in docs:
        label = labels.get(doc.doc_id)
        if not label or not doc.draft.markdown:
            continue
        valid_ids.add(label)
        blocks.append(
            wrap_untrusted(
                doc.draft.markdown[:MAX_SOURCE_CHARS],
                source_id=label,
                url=doc.draft.url or doc.draft.final_url or "",
                fetched_at=_iso(doc.draft.fetched_at),
            )
        )
    return "\n\n".join(blocks), valid_ids


async def _run_one_dimension(
    *,
    dimension: dict[str, Any],
    docs: list[CollectedDoc],
    labels: dict[str, str],
    llm: LLMService,
    budget=None,
) -> dict[str, Any]:
    name = str(dimension.get("name") or "").strip()
    description = str(dimension.get("description") or "").strip()
    fields = [str(f).strip() for f in (dimension.get("fields") or []) if str(f).strip()]

    base: dict[str, Any] = {
        "name": name,
        "description": description,
        "data_sufficient": False,
        "findings": [],
        "note": INSUFFICIENT_NOTE,
    }
    content, valid_ids = build_dimension_content(docs, labels)
    if not content:
        return base

    header = (
        f"维度名称：{name}\n"
        f"维度描述：{description}\n"
        f"期望输出字段：{', '.join(fields) if fields else '（未指定）'}\n\n"
        "已采集来源：\n"
    )
    try:
        extraction = await asyncio.wait_for(
            llm.structured(
                CustomDimensionExtraction,
                load_prompt("custom_dimension"),
                f"{header}\n{content}",
                purpose="custom_dimension",
            ),
            timeout=LLM_TIMEOUT_S,
        )
    except asyncio.TimeoutError:
        base["note"] = "数据不足：该维度分析超时"
        return base
    except LLMError as exc:
        logger.warning("custom_dimension_llm_failed", code=exc.code)
        base["note"] = "数据不足：该维度分析失败"
        return base
    except Exception as exc:  # noqa: BLE001
        logger.warning("custom_dimension_failed", exc_type=type(exc).__name__)
        base["note"] = "数据不足：该维度分析失败"
        return base

    findings: list[dict[str, Any]] = []
    for finding in extraction.findings:
        citations = [sid for sid in finding.source_ids if sid in valid_ids]
        statement = finding.statement.strip()
        if not statement or not citations:
            continue
        findings.append({"statement": statement, "citations": citations})

    data_sufficient = bool(extraction.data_sufficient and findings)
    note = extraction.note.strip() or ("" if data_sufficient else INSUFFICIENT_NOTE)
    if not data_sufficient and not note:
        note = INSUFFICIENT_NOTE
    return {
        "name": name,
        "description": description,
        "data_sufficient": data_sufficient,
        "findings": findings if data_sufficient else findings,  # 保留有据可查的条目
        "note": note or None,
    }


async def extract_custom_dimensions(
    *,
    sessionmaker: async_sessionmaker[AsyncSession],
    job_id: str,
    scopes: list[ScopeTarget],
    collected: list[CollectedDoc],
    labels: dict[str, str],
    custom_dimensions: list[dict[str, Any]],
    llm: LLMService,
    settings: Settings,
    budget=None,
) -> list[dict[str, Any]]:
    if not custom_dimensions:
        return []
    semaphore = asyncio.Semaphore(3)

    async def run(dimension: dict[str, Any]) -> dict[str, Any]:
        async with semaphore:
            return await _run_one_dimension(
                dimension=dimension,
                docs=collected,
                labels=labels,
                llm=llm,
                budget=budget,
            )

    items = list(await asyncio.gather(*(run(d) for d in custom_dimensions)))

    async with sessionmaker() as session:
        succeeded = any(item["data_sufficient"] for item in items)
        session.add(
            ExtractionRecord(
                id=uuid7(),
                job_id=job_id,
                scope_key="all",
                field_group="custom",
                payload_json={"items": items},
                status="ok" if succeeded else "failed",
                model=settings.llm_model_default if succeeded else None,
                prompt_version=PROMPT_VERSION if succeeded else None,
                error_code=None if succeeded else "INSUFFICIENT_DATA",
            )
        )
        job = await session.get(AnalysisJob, job_id)
        if job is not None:
            snapshot = dict(job.progress_json or {})
            snapshot.update({"stage": "extract", "percent": max(90.0, float(snapshot.get("percent", 0)))})
            job.progress_json = snapshot
        await add_job_event(
            session,
            job_id,
            "progress",
            {
                "stage": "extract",
                "competitor_key": "all",
                "field_group": "custom",
                "status": "ok" if succeeded else "failed",
                "count": len(items),
            },
        )
        await session.commit()
    return items
