"""extract 阶段（M2：定价 / 功能 / 评论 / 社交 四类抽取；设计文档 §5.2 / §6.4）。

- 每个 scope 并行执行 4 个抽取（每个抽取独立超时 90s，structured 内部失败重试 1 次）；
- 确定性部分：
  * 定价：pricing.normalize_plan 归一化；
  * 功能：类目归一到固定类目表；无有效证据 → unknown（AC-016）；
  * 评审：摘录截断至 25 词；
  * 证据校验：source_id 必须属于该 scope 本次采集的来源编号，否则丢弃；
- 失败降级：某字段组失败或校验不通过 → 写入 status=failed 的 ExtractionRecord，报告对应部分显示
  unknown / “数据不足”，不编造数据。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.adapters.base import ScopeTarget
from app.config import Settings
from app.llm.client import LLMService
from app.llm.injection import wrap_untrusted
from app.llm.prompts import PROMPT_VERSION, load_feature_categories, load_prompt
from app.llm.providers.deepseek import LLMError
from app.llm.schemas import (
    FeatureExtraction,
    PricingExtraction,
    ReviewDigest,
    SocialDigest,
)
from app.models import AnalysisJob, ExtractionRecord
from app.observability import get_logger
from app.pipeline.collect import CollectedDoc
from app.pipeline.pricing import normalize_plan
from app.services.events import add_job_event
from app.tools.context import ToolContext
from app.utils.ids import uuid7

logger = get_logger("app.pipeline.extract")

MAX_SOURCE_CHARS = 40_000
LLM_TIMEOUT_S = 90
EXTRACT_CONCURRENCY = 4
FIELD_GROUPS = ("pricing", "features", "reviews", "social")

_GROUP_SOURCE_TYPES: dict[str, tuple[str, ...]] = {
    "pricing": ("official", "pricing"),
    "features": ("official", "pricing"),
    "reviews": ("reviews",),
    "social": ("social",),
}
_GROUP_PROMPTS: dict[str, str] = {
    "pricing": "extract_pricing",
    "features": "extract_features",
    "reviews": "digest_reviews",
    "social": "digest_social",
}


@dataclass
class ExtractionResults:
    pricing: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    features: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    reviews: dict[str, dict[str, Any]] = field(default_factory=dict)
    social: dict[str, dict[str, Any]] = field(default_factory=dict)
    any_failed: bool = False


def _iso(value: datetime | None) -> str:
    value = value or datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def build_group_content(
    docs: list[CollectedDoc], labels: dict[str, str]
) -> tuple[str, set[str], list[str]]:
    """拼装不可信来源内容块，返回 (content, 可用 source_id 集合, 平台列表)。"""
    blocks: list[str] = []
    valid_ids: set[str] = set()
    platforms: list[str] = []
    for doc in docs:
        label = labels.get(doc.doc_id)
        if not label or not doc.draft.markdown:
            continue
        valid_ids.add(label)
        if doc.draft.platform not in platforms:
            platforms.append(doc.draft.platform)
        blocks.append(
            wrap_untrusted(
                doc.draft.markdown[:MAX_SOURCE_CHARS],
                source_id=label,
                url=doc.draft.url or doc.draft.final_url or "",
                fetched_at=_iso(doc.draft.fetched_at),
            )
        )
    return "\n\n".join(blocks), valid_ids, platforms


def _prompt_for(group: str) -> str:
    prompt = load_prompt(_GROUP_PROMPTS[group])
    if group == "features":
        prompt = prompt.replace("{categories}", "\n  ".join(load_feature_categories()))
    return prompt


def _normalize_category(raw: str) -> str:
    categories = load_feature_categories()
    value = (raw or "").strip()
    for category in categories:
        if value.lower() == category.lower():
            return category
    lowered = value.lower()
    for category in categories:
        if category.lower() in lowered or lowered in category.lower():
            return category
    return "Other"


def _truncate_words(text: str, max_words: int = 25) -> str:
    words = (text or "").split()
    if len(words) <= max_words:
        return (text or "").strip()
    return " ".join(words[:max_words]) + "…"


def postprocess_features(
    extraction: FeatureExtraction, valid_ids: set[str]
) -> list[dict[str, Any]]:
    features: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in extraction.features:
        name = item.name.strip()
        if not name:
            continue
        category = _normalize_category(item.category)
        source_ids = [sid for sid in item.source_ids if sid in valid_ids]
        status: Literal["supported", "partial", "unsupported", "unknown"] = item.status
        if not source_ids:
            # AC-016：无证据不得显示为支持/不支持
            status = "unknown"
        key = (name.lower(), category)
        if key in seen:
            continue
        seen.add(key)
        features.append(
            {
                "name": name,
                "category": category,
                "status": status,
                "source_ids": source_ids,
            }
        )
    return features


def postprocess_reviews(
    digest: ReviewDigest, valid_ids: set[str], platforms: list[str]
) -> dict[str, Any]:
    def _themes(items: list) -> list[dict[str, Any]]:
        result = []
        for theme in items:
            citations = [sid for sid in theme.source_ids if sid in valid_ids]
            if not citations:
                continue
            result.append(
                {
                    "theme": theme.theme.strip(),
                    "excerpt": _truncate_words(theme.excerpt, 25),
                    "source_ids": citations,
                }
            )
        return result[:5]

    return {
        "platforms": platforms,
        "rating": digest.rating,
        "review_count": digest.review_count,
        "source_ids": sorted(valid_ids),
        "pros": _themes(digest.pros),
        "cons": _themes(digest.cons),
    }


def postprocess_social(digest: SocialDigest, valid_ids: set[str], platforms: list[str]) -> dict[str, Any]:
    topics = []
    for topic in digest.topics[:5]:
        citations = [sid for sid in topic.source_ids if sid in valid_ids]
        if not citations:
            continue
        topics.append(
            {"topic": topic.topic.strip(), "summary": topic.summary.strip(), "source_ids": citations}
        )
    return {
        "platforms": platforms,
        "mention_level": digest.mention_level,
        "sentiment": digest.sentiment,
        "source_ids": sorted(valid_ids),
        "topics": topics,
    }


_SCHEMAS: dict[str, type[BaseModel]] = {
    "pricing": PricingExtraction,
    "features": FeatureExtraction,
    "reviews": ReviewDigest,
    "social": SocialDigest,
}


async def _extract_group(
    *,
    group: str,
    scope: ScopeTarget,
    docs: list[CollectedDoc],
    labels: dict[str, str],
    llm: LLMService,
    budget=None,
) -> tuple[dict[str, Any], str, str | None]:
    """返回 (payload, status, error_code)。"""
    content, valid_ids, platforms = build_group_content(docs, labels)
    if not content:
        return {}, "failed", f"NO_{group.upper()}_SOURCE"

    schema = _SCHEMAS[group]
    try:
        result: Any = await asyncio.wait_for(
            llm.structured(
                schema,
                _prompt_for(group),
                content,
                purpose=_GROUP_PROMPTS[group],
                budget=budget,
            ),
            timeout=LLM_TIMEOUT_S,
        )
    except asyncio.TimeoutError:
        return {}, "failed", "LLM_TIMEOUT"
    except LLMError as exc:
        return {}, "failed", exc.code
    except Exception as exc:  # noqa: BLE001 — 任何抽取/解析异常降级为 failed（不编造）
        logger.warning(
            "extract_group_error",
            scope_key=scope.key,
            group=group,
            exc_type=type(exc).__name__,
        )
        return {}, "failed", "EXTRACTION_FAILED"

    if group == "pricing":
        plans = []
        for plan in result.plans:
            payload = plan.model_dump()
            payload["source_ids"] = [sid for sid in payload["source_ids"] if sid in valid_ids]
            plans.append(normalize_plan(payload))
        return {"plans": plans, "notes": result.notes}, "ok", None
    if group == "features":
        return {"features": postprocess_features(result, valid_ids)}, "ok", None
    if group == "reviews":
        return postprocess_reviews(result, valid_ids, platforms), "ok", None
    return postprocess_social(result, valid_ids, platforms), "ok", None


async def extract_stage(
    *,
    sessionmaker: async_sessionmaker[AsyncSession],
    job_id: str,
    scopes: list[ScopeTarget],
    collected: list[CollectedDoc],
    labels: dict[str, str],
    llm: LLMService,
    settings: Settings,
    ctx: ToolContext,
    skip_groups: set[str] | None = None,
) -> ExtractionResults:
    results = ExtractionResults()
    skipped = skip_groups or set()
    active_groups = [group for group in FIELD_GROUPS if group not in skipped]
    semaphore = asyncio.Semaphore(EXTRACT_CONCURRENCY)
    lock = asyncio.Lock()
    total_groups = len(scopes) * len(active_groups)
    progress = {"completed": 0}

    async def run_group(scope: ScopeTarget, group: str) -> None:
        allowed_types = _GROUP_SOURCE_TYPES[group]
        docs = [
            doc
            for doc in collected
            if doc.draft.scope_key == scope.key
            and doc.draft.source_type in allowed_types
            and doc.draft.status in ("ok", "partial")
            and doc.draft.markdown
        ]
        async with semaphore:
            payload, status, error_code = await _extract_group(
                group=group, scope=scope, docs=docs, labels=labels, llm=llm, budget=ctx.budget
            )

        if status == "ok":
            if group == "pricing":
                results.pricing[scope.key] = payload.get("plans", [])
            elif group == "features":
                results.features[scope.key] = payload.get("features", [])
            elif group == "reviews":
                results.reviews[scope.key] = payload
            else:
                results.social[scope.key] = payload
        else:
            results.any_failed = True
            if group == "pricing":
                results.pricing.setdefault(scope.key, [])
            elif group == "features":
                results.features.setdefault(scope.key, [])
            elif group == "reviews":
                results.reviews.setdefault(
                    scope.key,
                    {"platforms": [], "rating": None, "review_count": None, "source_ids": [], "pros": [], "cons": []},
                )
            else:
                results.social.setdefault(
                    scope.key,
                    {"platforms": [], "mention_level": "unknown", "sentiment": "unknown", "source_ids": [], "topics": []},
                )

        # 锁内写库：保证进度快照与事件 seq 的提交顺序一致（避免并发写覆盖/seq 冲突）
        async with lock:
            progress["completed"] += 1
            percent = (
                round(70 + progress["completed"] / total_groups * 20, 1)
                if total_groups
                else 90.0
            )
            async with sessionmaker() as session:
                session.add(
                    ExtractionRecord(
                        id=uuid7(),
                        job_id=job_id,
                        scope_key=scope.key,
                        field_group=group,
                        payload_json=payload,
                        status=status,
                        model=settings.llm_model_default if status == "ok" else None,
                        prompt_version=PROMPT_VERSION if status == "ok" else None,
                        error_code=error_code,
                    )
                )
                job = await session.get(AnalysisJob, job_id)
                if job is not None:
                    snapshot = dict(job.progress_json or {})
                    snapshot.update(
                        {
                            "stage": "extract",
                            "percent": max(percent, float(snapshot.get("percent", 0))),
                        }
                    )
                    job.progress_json = snapshot
                await add_job_event(
                    session,
                    job_id,
                    "progress",
                    {
                        "stage": "extract",
                        "competitor_key": scope.key,
                        "field_group": group,
                        "status": status,
                        "error_code": error_code,
                        "percent": percent,
                    },
                )
                await session.commit()

    await asyncio.gather(
        *(run_group(scope, group) for scope in scopes for group in active_groups)
    )
    return results
