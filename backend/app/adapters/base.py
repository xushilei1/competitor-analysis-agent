"""来源适配器契约（设计文档 §11.1）。

适配器只负责"发现 URL、调用工具、解析为统一结构"，产出 `SourceDocumentDraft`；
平台差异留在 adapters/ 内，不写业务表。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

SourceType = Literal["official", "pricing", "reviews", "social"]
SourceStatus = Literal["ok", "partial", "unavailable", "no_data"]


@dataclass
class ScopeTarget:
    key: str  # "main" 或 "c1" / "c2" ...
    name: str
    website_url: str | None = None


@dataclass
class SourceDocumentDraft:
    scope_key: str
    source_type: SourceType
    platform: str
    url: str
    status: SourceStatus
    final_url: str | None = None
    title: str | None = None
    snippet: str | None = None
    content_hash: str | None = None
    fetched_at: datetime | None = None
    error_code: str | None = None
    truncated: bool = False
    markdown: str | None = field(default=None, repr=False)


@runtime_checkable
class SourceAdapter(Protocol):
    source_type: SourceType

    async def collect(self, ctx, target: ScopeTarget) -> list[SourceDocumentDraft]: ...
