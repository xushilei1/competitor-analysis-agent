"""产品识别与竞品发现 API 模型。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=80, description="产品名或官网 URL")


class ProductCandidateOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    website_url: str
    category: str = ""
    one_liner: str = ""
    confidence: float


class ResolveResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidates: list[ProductCandidateOut]
    needs_disambiguation: bool
    translated_query: str | None = Field(
        default=None, description="中文输入转换后的英文产品名（未翻译时为 null）"
    )


class ProductInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    website_url: str | None = Field(default=None, max_length=2048)
    category: str | None = Field(default=None, max_length=100)
    one_liner: str | None = Field(default=None, max_length=300)


class DiscoverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product: ProductInput


class CompetitorCandidateOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    website_url: str
    reason: str = ""


class DiscoverResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidates: list[CompetitorCandidateOut]


class ValidateCompetitorRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1, max_length=2048)


class ValidateCompetitorResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str
    title: str | None = None
