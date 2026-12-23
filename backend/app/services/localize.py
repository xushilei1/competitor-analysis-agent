"""报告语言切换（FR-018 / AC-038）：不重新采集，仅重写面向用户的文本与标签。

- 输入：现有报告内容 + 目标语言（zh / en）+ LLMService；
- 调用 `localize_report` 翻译叙事章节（总览/定位/优劣势/机会）与功能名、评论主题、社交话题；
- 引用编号、来源 URL、抓取时间保持不变，并重新走 `verify_report` 校验与置信度重算。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from app.llm.client import LLMService
from app.llm.injection import wrap_untrusted
from app.llm.prompts import load_prompt
from app.llm.providers.deepseek import LLMError
from app.llm.schemas import ReportLocalization
from app.pipeline.confidence import SourceMeta
from app.pipeline.verifier import verify_report
from app.schemas.report_v1 import (
    Claim,
    Opportunity,
    PositioningItem,
    PositioningSection,
    ReportContentV1,
    SwotItem,
    SwotSection,
)


def derive_source_meta(content: ReportContentV1) -> dict[str, SourceMeta]:
    """从报告自身推导用于校验/置信度计算的来源元数据（不访问数据库）。"""
    # coverage 记录 (scope, source_type, platform, url, status)；sources 用 id + url 关联
    status_by_key: dict[tuple[str, str], str] = {}
    for item in content.sections.coverage:
        if item.url:
            status_by_key[(item.source_type, item.url)] = item.status
    meta: dict[str, SourceMeta] = {}
    for source in content.sections.sources:
        status = status_by_key.get((source.source_type, source.url), "ok")
        meta[source.id] = SourceMeta(
            id=source.id, source_type=source.source_type, status=status, url=source.url
        )
    return meta


def _build_localization_payload(content: ReportContentV1, target_language: str) -> dict:
    sections = content.sections
    payload: dict = {"target_language": target_language}
    payload["overview"] = sections.overview.model_dump(mode="json") if sections.overview else None
    payload["positioning"] = (
        [item.model_dump(mode="json") for item in sections.positioning.items]
        if sections.positioning
        else []
    )
    payload["swot"] = (
        [item.model_dump(mode="json") for item in sections.swot.items] if sections.swot else []
    )
    payload["opportunities"] = (
        [item.model_dump(mode="json") for item in sections.opportunities]
        if sections.opportunities
        else []
    )
    payload["feature_names"] = (
        sorted({row.feature for row in sections.features.matrix}) if sections.features else []
    )
    review_themes: set[str] = set()
    if sections.reviews:
        for item in sections.reviews.items:
            for theme in [*item.pros, *item.cons]:
                review_themes.add(theme.theme)
    payload["review_themes"] = sorted(review_themes)
    social_topics: list[dict] = []
    seen_topics: set[str] = set()
    if sections.social:
        for item in sections.social.items:
            for topic in item.topics:
                if topic.topic in seen_topics:
                    continue
                seen_topics.add(topic.topic)
                social_topics.append({"topic": topic.topic, "summary": topic.summary})
    payload["social_topics"] = social_topics
    return payload


def _claim_from_localized(claim, fallback: Claim | None = None) -> Claim:
    base = fallback or Claim(statement="", claim_type="fact", confidence="low", citations=[])
    return Claim(
        statement=claim.statement,
        claim_type=claim.claim_type,
        confidence="low",  # 占位；verify_report 会重算
        citations=list(claim.citations) or list(base.citations),
        basis=claim.basis,
    )


def apply_localization(
    content: ReportContentV1, localization: ReportLocalization, target_language: str
) -> ReportContentV1:
    updated = content.model_copy(deep=True)
    sections = updated.sections

    if sections.overview is not None:
        sections.overview.summary = _claim_from_localized(
            localization.overview, sections.overview.summary
        )

    if sections.positioning is not None and localization.positioning:
        localized_by_scope = {item.scope_key: item for item in localization.positioning}
        new_items: list[PositioningItem] = []
        for item in sections.positioning.items:
            source_item = localized_by_scope.get(item.scope_key)
            if source_item is None:
                new_items.append(item)
                continue
            new_items.append(
                PositioningItem(
                    scope_key=item.scope_key,
                    target_users=list(source_item.target_users) or item.target_users,
                    statement=source_item.statement or item.statement,
                    claim_type="fact",
                    confidence="low",
                    citations=list(source_item.citations) or list(item.citations),
                )
            )
        sections.positioning = PositioningSection(items=new_items)

    if sections.swot is not None and localization.swot:
        localized_swot = {item.scope_key: item for item in localization.swot}
        new_swot: list[SwotItem] = []
        for item in sections.swot.items:
            source_item = localized_swot.get(item.scope_key)
            if source_item is None:
                new_swot.append(item)
                continue
            new_swot.append(
                SwotItem(
                    scope_key=item.scope_key,
                    strengths=[
                        _claim_from_localized(claim) for claim in source_item.strengths
                    ],
                    weaknesses=[
                        _claim_from_localized(claim) for claim in source_item.weaknesses
                    ],
                    note=None,  # 由 verifier 按目标语言重新生成“证据不足”说明
                )
            )
        sections.swot = SwotSection(items=new_swot)

    if sections.opportunities is not None and localization.opportunities:
        sections.opportunities = [
            Opportunity(
                title=item.title or "Opportunity",
                statement=item.statement,
                claim_type=item.claim_type,
                confidence="low",
                citations=list(item.citations),
                basis=item.basis,
            )
            for item in localization.opportunities
        ]

    feature_map = {pair.source: pair.translated for pair in localization.feature_names if pair.source}
    if sections.features is not None and feature_map:
        for row in sections.features.matrix:
            row.feature = feature_map.get(row.feature, row.feature)

    theme_map = {pair.source: pair.translated for pair in localization.review_themes if pair.source}
    if sections.reviews is not None and theme_map:
        for item in sections.reviews.items:
            for theme in [*item.pros, *item.cons]:
                theme.theme = theme_map.get(theme.theme, theme.theme)

    topic_map = {
        pair.source: pair for pair in localization.social_topics if pair.source
    }
    if sections.social is not None and topic_map:
        for item in sections.social.items:
            for topic in item.topics:
                translated = topic_map.get(topic.topic)
                if translated is None:
                    continue
                topic.topic = translated.translated or topic.topic
                if translated.translated_summary:
                    topic.summary = translated.translated_summary

    updated.language = target_language
    return updated


async def localize_report_content(
    *,
    content: ReportContentV1,
    target_language: str,
    llm: LLMService,
) -> ReportContentV1:
    if content.language == target_language:
        return content
    payload = _build_localization_payload(content, target_language)
    wrapped = wrap_untrusted(
        json.dumps(payload, ensure_ascii=False, default=str),
        source_id="DATA",
        url="internal://report",
        fetched_at=datetime.now(timezone.utc).isoformat(),
    )
    try:
        localization = await llm.structured(
            ReportLocalization,
            load_prompt("localize_report"),
            f"目标语言：{target_language}\n待翻译内容：\n{wrapped}",
            purpose="localize_report",
        )
    except LLMError as exc:
        raise exc
    localized = apply_localization(content, localization, target_language)
    verified, _stats = verify_report(localized, derive_source_meta(localized))
    return verified
