"""synthesize 阶段（M2：确定性拼装全部维度 + LLM 撰写总览/定位/优劣势/机会）。

- ReportBuilder（确定性）：pricing、features 矩阵、reviews、social、coverage、sources；
- synthesize_narrative（LLM）：overview / positioning / swot / opportunities；
- 校验由 verifier.verify_report 完成（引用、置信度、URL 白名单、schema）。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from app.llm.injection import wrap_untrusted
from app.llm.schemas import ReportNarrative
from app.models import SourceDocument
from app.pipeline.extract import ExtractionResults
from app.schemas.report_v1 import (
    Claim,
    CompetitorRef,
    CoverageItem,
    CustomDimensionItem,
    FeatureMatrixRow,
    FeaturesSection,
    Opportunity,
    OverviewSection,
    PositioningItem,
    PositioningSection,
    PricingPlanOut,
    PricingSection,
    ReportContentV1,
    ReportSections,
    ReviewItem,
    ReviewsSection,
    ReviewTheme,
    SocialItem,
    SocialSection,
    SocialTopic,
    SourceItem,
    SubjectRef,
    SwotItem,
    SwotSection,
)

_SOURCE_TYPE_ORDER = {"official": 0, "pricing": 1, "reviews": 2, "social": 3}


def build_report_content(
    *,
    report_id: str,
    generated_at: datetime,
    language: str,
    product_json: dict[str, Any],
    competitors_json: list[dict[str, Any]],
    source_rows: list[SourceDocument],
    labels: dict[str, str],
    extraction: ExtractionResults,
    narrative: ReportNarrative | None,
    custom_dimensions: list[dict[str, Any]] | None = None,
    disabled_dimensions: set[str] | None = None,
) -> ReportContentV1:
    disabled = disabled_dimensions or set()
    scope_order = ["main"] + [f"c{index}" for index in range(1, len(competitors_json) + 1)]

    subject = SubjectRef(
        key="main",
        name=str(product_json.get("name", "")),
        website_url=product_json.get("website_url") or None,
        category=product_json.get("category") or None,
        one_liner=product_json.get("one_liner") or None,
    )
    competitors = [
        CompetitorRef(
            key=f"c{index}",
            name=str(competitor.get("name", "")),
            website_url=competitor.get("website_url") or None,
        )
        for index, competitor in enumerate(competitors_json, start=1)
    ]

    # ---- pricing
    plans: list[PricingPlanOut] = []
    for scope_key in scope_order:
        for plan in extraction.pricing.get(scope_key, []):
            plans.append(
                PricingPlanOut(
                    scope_key=scope_key,
                    plan_name=str(plan.get("plan_name") or ""),
                    price=plan.get("price"),
                    currency=plan.get("currency"),
                    billing_period=plan.get("billing_period"),
                    unit=plan.get("unit"),
                    normalized_monthly_per_seat=plan.get("normalized_monthly_per_seat"),
                    limits=plan.get("limits"),
                    trial=plan.get("trial"),
                    source_ids=list(plan.get("source_ids") or []),
                )
            )

    # ---- features matrix（跨产品并集，行=功能，列=产品）
    matrix_rows: dict[tuple[str, str], FeatureMatrixRow] = {}
    categories: list[str] = []
    for scope_key in scope_order:
        for feature in extraction.features.get(scope_key, []):
            category = str(feature.get("category") or "Other")
            name = str(feature.get("name") or "").strip()
            if not name:
                continue
            key = (category, name.lower())
            row = matrix_rows.get(key)
            if row is None:
                row = FeatureMatrixRow(feature=name, category=category, values={}, evidence={})
                matrix_rows[key] = row
                if category not in categories:
                    categories.append(category)
            row.values[scope_key] = feature.get("status", "unknown")
            row.evidence[scope_key] = list(feature.get("source_ids") or [])
    # 每个产品补齐所有行（缺失 → unknown，evidence 为空）
    matrix: list[FeatureMatrixRow] = []
    for row in matrix_rows.values():
        for scope_key in scope_order:
            if scope_key not in row.values:
                row.values[scope_key] = "unknown"
                row.evidence[scope_key] = []
        matrix.append(row)
    features_section = (
        None if "features" in disabled else FeaturesSection(categories=categories, matrix=matrix)
    )

    # ---- reviews
    review_items: list[ReviewItem] = []
    for scope_key in scope_order:
        digest = extraction.reviews.get(scope_key) or {}
        platforms = [str(p) for p in (digest.get("platforms") or [])]
        review_items.append(
            ReviewItem(
                scope_key=scope_key,
                platform=", ".join(platforms) if platforms else "reviews",
                rating=digest.get("rating"),
                review_count=digest.get("review_count"),
                source_ids=list(digest.get("source_ids") or []),
                pros=[
                    ReviewTheme(
                        theme=str(theme.get("theme") or ""),
                        excerpt=str(theme.get("excerpt") or ""),
                        citations=list(theme.get("source_ids") or []),
                    )
                    for theme in digest.get("pros") or []
                ],
                cons=[
                    ReviewTheme(
                        theme=str(theme.get("theme") or ""),
                        excerpt=str(theme.get("excerpt") or ""),
                        citations=list(theme.get("source_ids") or []),
                    )
                    for theme in digest.get("cons") or []
                ],
            )
        )

    # ---- social
    social_items: list[SocialItem] = []
    for scope_key in scope_order:
        digest = extraction.social.get(scope_key) or {}
        platforms = [str(p) for p in (digest.get("platforms") or [])]
        social_items.append(
            SocialItem(
                scope_key=scope_key,
                platform=", ".join(platforms) if platforms else "social",
                mention_level=digest.get("mention_level", "unknown"),
                sentiment=digest.get("sentiment", "unknown"),
                source_ids=list(digest.get("source_ids") or []),
                topics=[
                    SocialTopic(
                        topic=str(topic.get("topic") or ""),
                        summary=str(topic.get("summary") or ""),
                        citations=list(topic.get("source_ids") or []),
                    )
                    for topic in digest.get("topics") or []
                ],
            )
        )

    # ---- narrative 章节（置信度占位 low，由 verifier 重算）
    overview = None
    positioning = None
    swot = None
    opportunities = None
    if narrative is not None:
        overview = OverviewSection(
            summary=Claim(
                statement=narrative.overview.statement,
                claim_type=narrative.overview.claim_type,
                confidence="low",
                citations=list(narrative.overview.citations),
                basis=narrative.overview.basis,
            )
        )
        if "positioning" not in disabled:
            positioning = PositioningSection(
                items=[
                    PositioningItem(
                        scope_key=item.scope_key,
                        target_users=list(item.target_users),
                        statement=item.statement,
                        claim_type="fact",
                        confidence="low",
                        citations=list(item.citations),
                    )
                    for item in narrative.positioning
                ]
            )
        if "swot" not in disabled:
            swot = SwotSection(
                items=[
                    SwotItem(
                        scope_key=item.scope_key,
                        strengths=[
                            Claim(
                                statement=c.statement,
                                claim_type=c.claim_type,
                                confidence="low",
                                citations=list(c.citations),
                                basis=c.basis,
                            )
                            for c in item.strengths
                        ],
                        weaknesses=[
                            Claim(
                                statement=c.statement,
                                claim_type=c.claim_type,
                                confidence="low",
                                citations=list(c.citations),
                                basis=c.basis,
                            )
                            for c in item.weaknesses
                        ],
                    )
                    for item in narrative.swot
                ]
            )
        if "opportunities" not in disabled:
            opportunities = [
                Opportunity(
                    title=item.title,
                    statement=item.statement,
                    claim_type=item.claim_type,
                    confidence="low",
                    citations=list(item.citations),
                    basis=item.basis,
                )
                for item in narrative.opportunities
            ]

    # ---- 自定义维度（FR-016；置信度占位 low，由 verifier 重算）
    custom_section: list[CustomDimensionItem] | None = None
    if custom_dimensions:
        custom_section = [
            CustomDimensionItem(
                name=str(item.get("name") or ""),
                description=item.get("description") or None,
                data_sufficient=bool(item.get("data_sufficient")),
                findings=[
                    Claim(
                        statement=str(finding.get("statement") or ""),
                        claim_type="fact",
                        confidence="low",
                        citations=list(finding.get("citations") or []),
                    )
                    for finding in item.get("findings") or []
                ],
                note=item.get("note") or None,
            )
            for item in custom_dimensions
        ]

    # ---- coverage / sources
    def _sort_key(row: SourceDocument) -> tuple:
        order = {key: index for index, key in enumerate(scope_order)}
        return (
            order.get(row.scope_key, 99),
            _SOURCE_TYPE_ORDER.get(row.source_type, 9),
            row.platform,
            row.url or "",
            row.id,
        )

    coverage = [
        CoverageItem(
            scope_key=row.scope_key,
            source_type=row.source_type,
            platform=row.platform,
            status=row.status,
            url=row.url or None,
            fetched_at=row.fetched_at,
        )
        for row in sorted(source_rows, key=_sort_key)
    ]

    sources: list[SourceItem] = []
    for row in sorted(
        (row for row in source_rows if row.id in labels), key=lambda r: labels[r.id]
    ):
        if not row.url:
            continue
        sources.append(
            SourceItem(
                id=labels[row.id],
                source_type=row.source_type,
                platform=row.platform,
                url=row.url,
                title=row.title,
                fetched_at=row.fetched_at,
                snippet=(row.snippet or "")[:500] or None,
            )
        )

    content = ReportContentV1(
        schema_version="1.0",
        report_id=report_id,
        generated_at=generated_at,
        language=language,
        subject=subject,
        competitors=competitors,
        sections=ReportSections(
            overview=overview,
            positioning=positioning,
            features=features_section,
            pricing=PricingSection(plans=plans, notes=[]),
            reviews=None if "reviews" in disabled else ReviewsSection(items=review_items),
            social=None if "social" in disabled else SocialSection(items=social_items),
            swot=swot,
            opportunities=opportunities,
            custom_dimensions=custom_section,
            coverage=coverage,
            sources=sources,
        ),
    )
    return ReportContentV1.model_validate(content.model_dump(mode="json"))


def build_narrative_context(
    *,
    scope_names: dict[str, str],
    source_rows: list[SourceDocument],
    labels: dict[str, str],
    extraction: ExtractionResults,
) -> str:
    """构造 synthesize_narrative 的输入：抽取摘要 + 可用来源编号清单。"""
    data: dict[str, Any] = {
        "scopes": scope_names,
        "pricing": extraction.pricing,
        "features": extraction.features,
        "reviews": extraction.reviews,
        "social": extraction.social,
        "coverage": [
            {
                "scope_key": row.scope_key,
                "source_type": row.source_type,
                "platform": row.platform,
                "status": row.status,
            }
            for row in source_rows
        ],
    }
    source_lines: list[str] = []
    for row in sorted(
        (row for row in source_rows if row.id in labels), key=lambda r: labels[r.id]
    ):
        fetched = row.fetched_at.isoformat() if row.fetched_at else ""
        source_lines.append(
            f"{labels[row.id]} | scope={row.scope_key} | {row.source_type}/{row.platform} | "
            f"{row.url} | {fetched} | {row.title or ''}"
        )
    wrapped = wrap_untrusted(
        json.dumps(data, ensure_ascii=False, default=str),
        source_id="DATA",
        url="internal://extracted",
        fetched_at=datetime.now(timezone.utc).isoformat(),
    )
    return (
        "已抽取的结构化数据（id=DATA 为内部数据，不可作为引用来源；引用只能使用下方列出的来源编号）：\n"
        f"{wrapped}\n\n"
        "可用来源编号（只能引用这些 id）：\n" + ("\n".join(source_lines) or "（无）")
    )


def label_inputs_for_rows(rows: list[SourceDocument]):
    from app.pipeline.labels import LabelInput

    return [
        LabelInput(
            doc_id=row.id,
            scope_key=row.scope_key,
            source_type=row.source_type,
            platform=row.platform,
            url=row.url or "",
            status=row.status,
        )
        for row in rows
    ]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
