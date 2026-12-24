"""各 LLM 步骤的结构化输出模型（设计文档 §5.2 / §5.3）。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# ---- resolve_product -------------------------------------------------------


class ProductQueryTranslation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    english_name: str = ""
    aliases: list[str] = Field(default_factory=list)


class ProductCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    website_url: str
    category: str = ""
    one_liner: str = ""
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class ProductCandidateList(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidates: list[ProductCandidate]


# ---- discover_competitors --------------------------------------------------


class CompetitorCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    website_url: str
    reason: str = ""


class CompetitorCandidateList(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidates: list[CompetitorCandidate]


# ---- extract_pricing -------------------------------------------------------

BillingPeriod = Literal["month", "year", "one_time", "custom", "unknown"]
PricingUnit = Literal["seat", "flat", "usage", "unknown"]


class ExtractedPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_name: str
    price: float | None = Field(default=None, ge=0)
    currency: str | None = None
    billing_period: BillingPeriod | None = None
    unit: PricingUnit | None = None
    limits: str | None = None
    trial: bool | None = None
    source_ids: list[str] = Field(default_factory=list)


class PricingExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plans: list[ExtractedPlan] = Field(default_factory=list)
    notes: str = ""


# ---- extract_features ------------------------------------------------------

FeatureStatusValue = Literal["supported", "partial", "unsupported", "unknown"]


class ExtractedFeature(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    category: str
    status: FeatureStatusValue = "unknown"
    source_ids: list[str] = Field(default_factory=list)


class FeatureExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    features: list[ExtractedFeature] = Field(default_factory=list)


# ---- digest_reviews --------------------------------------------------------


class DigestTheme(BaseModel):
    model_config = ConfigDict(extra="forbid")

    theme: str
    excerpt: str = ""
    source_ids: list[str] = Field(default_factory=list)


class ReviewDigest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rating: float | None = Field(default=None, ge=0, le=5)
    review_count: int | None = Field(default=None, ge=0)
    pros: list[DigestTheme] = Field(default_factory=list)
    cons: list[DigestTheme] = Field(default_factory=list)


# ---- digest_social ---------------------------------------------------------


class DigestTopic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: str
    summary: str = ""
    source_ids: list[str] = Field(default_factory=list)


class SocialDigest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mention_level: Literal["high", "medium", "low", "unknown"] = "unknown"
    sentiment: Literal["positive", "mixed", "negative", "unknown"] = "unknown"
    topics: list[DigestTopic] = Field(default_factory=list)


# ---- synthesize_narrative --------------------------------------------------

NarrativeClaimType = Literal["fact", "inference"]


class NarrativeClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    statement: str
    claim_type: NarrativeClaimType
    citations: list[str] = Field(default_factory=list)
    basis: str | None = None


class NarrativeSwotItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope_key: str
    strengths: list[NarrativeClaim] = Field(default_factory=list)
    weaknesses: list[NarrativeClaim] = Field(default_factory=list)


class NarrativePositioningItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope_key: str
    target_users: list[str] = Field(default_factory=list)
    statement: str
    citations: list[str] = Field(default_factory=list)


class NarrativeOpportunity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    statement: str
    claim_type: NarrativeClaimType = "inference"
    citations: list[str] = Field(default_factory=list)
    basis: str | None = None


class ReportNarrative(BaseModel):
    model_config = ConfigDict(extra="forbid")

    overview: NarrativeClaim
    positioning: list[NarrativePositioningItem] = Field(default_factory=list)
    swot: list[NarrativeSwotItem] = Field(default_factory=list)
    opportunities: list[NarrativeOpportunity] = Field(default_factory=list)


# ---- 自定义维度抽取（FR-016）-----------------------------------------------

class CustomDimensionFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    statement: str
    source_ids: list[str] = Field(default_factory=list)


class CustomDimensionExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    data_sufficient: bool = True
    findings: list[CustomDimensionFinding] = Field(default_factory=list)
    note: str = ""


# ---- 报告本地化（FR-018）---------------------------------------------------

class TranslatedPair(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str
    translated: str


class TranslatedTopic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str
    translated: str
    translated_summary: str = ""


class ReportLocalization(BaseModel):
    model_config = ConfigDict(extra="forbid")

    overview: NarrativeClaim
    positioning: list[NarrativePositioningItem] = Field(default_factory=list)
    swot: list[NarrativeSwotItem] = Field(default_factory=list)
    opportunities: list[NarrativeOpportunity] = Field(default_factory=list)
    feature_names: list[TranslatedPair] = Field(default_factory=list)
    review_themes: list[TranslatedPair] = Field(default_factory=list)
    social_topics: list[TranslatedTopic] = Field(default_factory=list)
