"""任务 API 模型（设计文档 §9）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.products import ProductInput


class CompetitorInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    website_url: str = Field(min_length=1, max_length=2048)


DisableableDimension = Literal[
    "positioning", "features", "reviews", "social", "swot", "opportunities"
]
MAX_CUSTOM_DIMENSIONS = 3
MAX_EXTRA_URLS = 10


class CustomDimension(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=500)
    fields: list[str] = Field(default_factory=list, max_length=10)


class ExtraUrl(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope_key: str = Field(default="main", max_length=64, description="main 或 c1/c2…")
    url: str = Field(min_length=1, max_length=2048)


class JobOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: Literal["zh", "en"] = "zh"
    force_refresh: bool = False
    dimensions: list[str] | None = None  # 兼容旧字段（保留不用）
    disabled_dimensions: list[DisableableDimension] = Field(
        default_factory=list, description="被取消勾选的默认分析维度"
    )
    custom_dimensions: list[CustomDimension] = Field(
        default_factory=list, max_length=MAX_CUSTOM_DIMENSIONS
    )
    extra_urls: list[ExtraUrl] = Field(default_factory=list, max_length=MAX_EXTRA_URLS)


class JobCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product: ProductInput
    competitors: list[CompetitorInput]
    options: JobOptions = Field(default_factory=JobOptions)


class JobCreateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_token: str | None
    status: str
    report_access_token: str | None = None
    duplicate: bool = False


class ProgressUnit(BaseModel):
    model_config = ConfigDict(extra="allow")

    competitor_key: str
    source_type: str
    status: str


class JobProgressOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stage: str | None = None
    completed_units: int = 0
    total_units: int = 0
    percent: float = 0.0
    units: list[ProgressUnit] = Field(default_factory=list)


class JobErrorOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    stage: str | None = None


class JobStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    stage: str | None = None
    progress: JobProgressOut = Field(default_factory=JobProgressOut)
    error: JobErrorOut | None = None
    report_access_token: str | None = None
    manage_token: str | None = None
    report_id: str | None = None
    created_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class CancelResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str


class RerunResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_token: str | None
    status: str
    duplicate: bool = False


class HistoryReportItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_id: str
    title: str
    product_name: str = ""
    competitor_names: list[str] = Field(default_factory=list)
    created_at: datetime | None = None
    expires_at: datetime | None = None
    access_token: str
    link_active: bool = True
    schema_version: str = "1.0"


class HistoryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reports: list[HistoryReportItem] = Field(default_factory=list)


TERMINAL_STATUSES = frozenset({"succeeded", "partial_success", "failed", "cancelled"})
SUCCESS_STATUSES = frozenset({"succeeded", "partial_success"})


def progress_from_json(raw: dict[str, Any] | None) -> JobProgressOut:
    if not isinstance(raw, dict):
        return JobProgressOut()
    units_raw = raw.get("units") or []
    units = [
        ProgressUnit(
            competitor_key=str(u.get("competitor_key", "")),
            source_type=str(u.get("source_type", "")),
            status=str(u.get("status", "")),
        )
        for u in units_raw
        if isinstance(u, dict)
    ]
    return JobProgressOut(
        stage=raw.get("stage"),
        completed_units=int(raw.get("completed_units") or 0),
        total_units=int(raw.get("total_units") or 0),
        percent=float(raw.get("percent") or 0.0),
        units=units,
    )
