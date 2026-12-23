"""置信度规则（confidence.py）与报告校验器（verifier.py）。"""

from __future__ import annotations

from datetime import datetime, timezone

from app.pipeline.confidence import SourceMeta, compute_confidence
from app.pipeline.verifier import verify_report
from app.schemas.report_v1 import (
    Claim,
    CompetitorRef,
    FeatureMatrixRow,
    FeaturesSection,
    Opportunity,
    OverviewSection,
    PositioningItem,
    PositioningSection,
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


def _meta(source_type: str, status: str = "ok") -> SourceMeta:
    return SourceMeta(id="S", source_type=source_type, status=status)


def test_confidence_rules() -> None:
    meta = {
        "S01": SourceMeta("pricing", "official", "ok", "https://a.example/pricing"),
        "S02": SourceMeta("reviews", "g2", "ok", "https://g2.com/a"),
        "S03": SourceMeta("social", "reddit", "ok", "https://reddit.com/a"),
        "S04": SourceMeta("pricing", "official", "partial", "https://b.example/pricing"),
    }
    # 官方 + ≥2 独立来源 → high
    assert compute_confidence("fact", ["S01", "S02"], meta) == "high"
    # 仅 1 个官方来源 → medium
    assert compute_confidence("fact", ["S01"], meta) == "medium"
    # ≥2 非官方来源一致 → medium
    assert compute_confidence("fact", ["S02", "S03"], meta) == "medium"
    # 仅 1 个非官方来源 → low
    assert compute_confidence("fact", ["S02"], meta) == "low"
    # 依赖 partial 来源 → low
    assert compute_confidence("fact", ["S04", "S02"], meta) == "low"
    # 无引用 / 引用不存在的来源 → low
    assert compute_confidence("fact", [], meta) == "low"
    assert compute_confidence("fact", ["S99"], meta) == "low"
    # 推断恒为 low（即使有官方来源）
    assert compute_confidence("inference", ["S01", "S02"], meta) == "low"


def _base_content(sources: list[SourceItem]) -> ReportContentV1:
    return ReportContentV1(
        report_id="r1",
        generated_at=datetime.now(timezone.utc),
        subject=SubjectRef(name="Acme", website_url="https://acme.example"),
        competitors=[CompetitorRef(key="c1", name="Beta", website_url="https://beta.example")],
        sections=ReportSections(
            pricing=PricingSection(plans=[], notes=[]),
            coverage=[],
            sources=sources,
        ),
    )


def _sources() -> list[SourceItem]:
    now = datetime.now(timezone.utc)
    return [
        SourceItem(id="S01", source_type="pricing", platform="official", url="https://acme.example/pricing", fetched_at=now),
        SourceItem(id="S02", source_type="reviews", platform="g2", url="https://g2.com/acme", fetched_at=now),
        SourceItem(id="S03", source_type="social", platform="reddit", url="https://reddit.com/acme", fetched_at=now),
    ]


def _meta_from(sources: list[SourceItem]) -> dict[str, SourceMeta]:
    return {s.id: SourceMeta(id=s.id, source_type=s.source_type, status="ok", url=s.url) for s in sources}


def test_verifier_drops_unverifiable_claims_and_recomputes_confidence() -> None:
    sources = _sources()
    content = _base_content(sources)
    content.sections.overview = OverviewSection(
        summary=Claim(
            statement="参考 https://evil.example/x 与 https://acme.example/pricing 的结论",
            claim_type="fact",
            confidence="high",  # 模型声称 high，应被重算
            citations=["S01", "S02", "S99"],
        )
    )
    content.sections.positioning = PositioningSection(
        items=[
            PositioningItem(scope_key="main", statement="有引用", citations=["S01"]),
            PositioningItem(scope_key="main", statement="无引用的事实", citations=[]),
            PositioningItem(scope_key="c1", statement="只有非法引用", citations=["S99"]),
            PositioningItem(scope_key="cX", statement="未知范围", citations=["S01"]),
        ]
    )
    content.sections.reviews = ReviewsSection(
        items=[
            ReviewItem(
                scope_key="main",
                platform="g2",
                rating=4.5,
                source_ids=["S02"],
                pros=[
                    ReviewTheme(theme="易用", excerpt="easy", citations=["S02"]),
                    ReviewTheme(theme="无来源主题", excerpt="x", citations=["S99"]),
                ],
            )
        ]
    )
    content.sections.social = SocialSection(
        items=[
            SocialItem(
                scope_key="main",
                platform="reddit",
                mention_level="medium",
                sentiment="mixed",
                source_ids=["S03"],
                topics=[SocialTopic(topic="定价", summary="贵", citations=["S03"])],
            )
        ]
    )

    verified, stats = verify_report(content, _meta_from(sources))

    overview = verified.sections.overview
    assert overview is not None
    assert "evil.example" not in overview.summary.statement
    assert "acme.example/pricing" in overview.summary.statement  # 白名单 URL 保留
    assert overview.summary.citations == ["S01", "S02"]
    assert overview.summary.confidence == "high"  # 官方 + 2 来源
    assert stats.removed_urls >= 1

    positioning = verified.sections.positioning
    assert positioning is not None
    assert [item.scope_key for item in positioning.items] == ["main"]
    assert positioning.items[0].confidence == "medium"  # 仅 1 官方来源

    reviews = verified.sections.reviews
    assert reviews is not None
    assert len(reviews.items[0].pros) == 1
    assert reviews.items[0].pros[0].citations == ["S02"]
    assert stats.dropped_claims >= 3


def test_verifier_features_evidence_and_swot_insufficient_note() -> None:
    sources = _sources()
    content = _base_content(sources)
    content.sections.features = FeaturesSection(
        categories=["Integrations & API"],
        matrix=[
            FeatureMatrixRow(
                feature="API access",
                category="Integrations & API",
                values={"main": "supported", "c1": "supported"},
                evidence={"main": ["S01"], "c1": ["S99"]},  # c1 证据非法
            )
        ],
    )
    content.sections.swot = SwotSection(
        items=[
            SwotItem(
                scope_key="main",
                strengths=[
                    Claim(statement="优势 1", claim_type="fact", confidence="high", citations=["S01"]),
                ],
                weaknesses=[
                    Claim(statement="劣势 1", claim_type="fact", confidence="low", citations=["S02"]),
                ],
            )
        ]
    )

    verified, _ = verify_report(content, _meta_from(sources))

    row = verified.sections.features.matrix[0]
    assert row.values == {"main": "supported", "c1": "unknown"}  # 无有效证据 → unknown
    assert row.evidence["c1"] == []

    swot_items = {item.scope_key: item for item in verified.sections.swot.items}
    assert set(swot_items) == {"main", "c1"}  # 缺失的 scope 也补齐
    assert "证据不足" in (swot_items["main"].note or "")
    assert swot_items["main"].strengths[0].confidence == "medium"  # 重算覆盖模型 high
    assert "证据不足" in (swot_items["c1"].note or "")


def test_verifier_opportunities_require_valid_citations() -> None:
    sources = _sources()
    content = _base_content(sources)
    content.sections.opportunities = [
        Opportunity(
            title="有效机会",
            statement="基于评论价格偏高",
            claim_type="inference",
            confidence="high",
            citations=["S02"],
            basis="评论主题",
        ),
        Opportunity(
            title="无效引用",
            statement="引用了 DATA",
            claim_type="inference",
            confidence="low",
            citations=["DATA"],
        ),
        Opportunity(
            title="仅推断依据",
            statement="无引用但有 basis",
            claim_type="inference",
            confidence="low",
            citations=[],
            basis="推理依据",
        ),
    ]
    verified, stats = verify_report(content, _meta_from(sources))
    opportunities = verified.sections.opportunities or []
    assert [o.title for o in opportunities] == ["有效机会", "仅推断依据"]
    assert all(o.confidence == "low" for o in opportunities)
    assert stats.dropped_claims == 1
