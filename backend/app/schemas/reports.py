"""报告 API 模型。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.schemas.report_v1 import ReportContentV1


class ReportResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_id: str
    schema_version: str
    generated_at: datetime | None = None
    content: ReportContentV1


class LinkUpdateRequest(BaseModel):
    """FR-015 报告访问链接管理。"""

    model_config = ConfigDict(extra="forbid")

    expires_at: datetime | None = None
    regenerate_access_link: bool = False
    revoke: bool = False


class LinkUpdateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_id: str
    access_token: str | None = None
    expires_at: datetime | None = None
    revoked: bool = False


class LanguageUpdateRequest(BaseModel):
    """FR-018 报告语言切换。"""

    model_config = ConfigDict(extra="forbid")

    language: Literal["zh", "en"]
