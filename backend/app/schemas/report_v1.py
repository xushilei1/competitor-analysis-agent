"""报告内容 schema v1（设计文档 §10.1）。

M2 起覆盖完整 FR-003/FR-008 维度：overview / positioning / features / pricing /
reviews / social / swot / opportunities / coverage / sources。
旧版（M1）报告缺少的章节保留为可选（None），保证历史报告按原 schema_version 可读。
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ClaimType = Literal["fact", "inference"]
Confidence = Literal["high", "medium", "low"]
FeatureStatus = Literal["supported", "partial", "unsupported", "unknown"]
MentionLevel = Literal["high", "medium", "low", "unknown"]
Sentiment = Literal["positive", "mixed", "negative", "unknown"]


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    statement: str
    claim_type: ClaimType
    confidence: Confidence
    citations: list[str] = Field(default_factory=list)
    basis: str | None = None


class SubjectRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: Literal["main"] = "main"
    name: str
    website_url: str | None = None
    category: str | None = None
    one_liner: str | None = None


class CompetitorRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    name: str
    website_url: str | None = None


# ---- overview / positioning -------------------------------------------------


class OverviewSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: Claim


class PositioningItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope_key: str
    target_users: list[str] = Field(default_factory=list)
    statement: str
    claim_type: ClaimType = "fact"
    confidence: Confidence = "medium"
    citations: list[str] = Field(default_factory=list)


class PositioningSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[PositioningItem] = Field(default_factory=list)


# ---- features matrix --------------------------------------------------------


class FeatureMatrixRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    feature: str
    category: str
    values: dict[str, FeatureStatus] = Field(default_factory=dict)
    evidence: dict[str, list[str]] = Field(default_factory=dict)


class FeaturesSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    categories: list[str] = Field(default_factory=list)
    matrix: list[FeatureMatrixRow] = Field(default_factory=list)


# ---- pricing ----------------------------------------------------------------


class PricingPlanOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope_key: str
    plan_name: str
    price: float | None = None
    currency: str | None = None
    billing_period: str | None = None
    unit: str | None = None
    normalized_monthly_per_seat: float | None = None
    limits: str | None = None
    trial: bool | None = None
    source_ids: list[str] = Field(default_factory=list)


class PricingSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plans: list[PricingPlanOut] = Field(default_factory=list)
    notes: list[Claim] = Field(default_factory=list)


# ---- reviews / social -------------------------------------------------------


class ReviewTheme(BaseModel):
    model_config = ConfigDict(extra="forbid")

    theme: str
    excerpt: str = ""
    citations: list[str] = Field(default_factory=list)


class ReviewItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope_key: str
    platform: str
    rating: float | None = None
    review_count: int | None = None
    source_ids: list[str] = Field(default_factory=list)
    pros: list[ReviewTheme] = Field(default_factory=list)
    cons: list[ReviewTheme] = Field(default_factory=list)


class ReviewsSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ReviewItem] = Field(default_factory=list)


class SocialTopic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: str
    summary: str = ""
    citations: list[str] = Field(default_factory=list)


class SocialItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope_key: str
    platform: str
    mention_level: MentionLevel = "unknown"
    sentiment: Sentiment = "unknown"
    source_ids: list[str] = Field(default_factory=list)
    topics: list[SocialTopic] = Field(default_factory=list)


class SocialSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[SocialItem] = Field(default_factory=list)


# ---- swot / opportunities ---------------------------------------------------


class SwotItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope_key: str
    strengths: list[Claim] = Field(default_factory=list)
    weaknesses: list[Claim] = Field(default_factory=list)
    note: str | None = None


class SwotSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[SwotItem] = Field(default_factory=list)


class Opportunity(Claim):
    model_config = ConfigDict(extra="forbid")

    title: str


# ---- custom dimensions (FR-016) --------------------------------------------


class CustomDimensionItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str | None = None
    data_sufficient: bool = True
    findings: list[Claim] = Field(default_factory=list)
    note: str | None = None


# ---- coverage / sources -----------------------------------------------------


class CoverageItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope_key: str
    source_type: str
    platform: str
    status: str
    url: str | None = None
    fetched_at: datetime | None = None


class SourceItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    source_type: str
    platform: str
    url: str
    title: str | None = None
    fetched_at: datetime | None = None
    snippet: str | None = None


class ReportSections(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pricing: PricingSection = Field(default_factory=PricingSection)
    coverage: list[CoverageItem] = Field(default_factory=list)
    sources: list[SourceItem] = Field(default_factory=list)
    # M2 完整章节；旧报告可能缺失（None）
    overview: OverviewSection | None = None
    positioning: PositioningSection | None = None
    features: FeaturesSection | None = None
    reviews: ReviewsSection | None = None
    social: SocialSection | None = None
    swot: SwotSection | None = None
    opportunities: list[Opportunity] | None = None
    custom_dimensions: list[CustomDimensionItem] | None = None


class ReportContentV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = "1.0"
    report_id: str
    generated_at: datetime
    language: str = "zh"
    subject: SubjectRef
    competitors: list[CompetitorRef] = Field(default_factory=list)
    sections: ReportSections
