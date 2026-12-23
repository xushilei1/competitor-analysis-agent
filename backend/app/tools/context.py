"""工具执行上下文（设计文档 §4.2）。"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

CANCELLED = "CANCELLED"


class BudgetState(BaseModel):
    """单任务成本预算状态（$）。"""

    model_config = ConfigDict(extra="forbid")

    spent_usd: float = 0.0
    limit_usd: float = 0.0

    def add(self, cost_usd: float) -> None:
        self.spent_usd = round(self.spent_usd + max(cost_usd, 0.0), 6)

    @property
    def ratio(self) -> float:
        if self.limit_usd <= 0:
            return 0.0
        return self.spent_usd / self.limit_usd


class ToolContext(BaseModel):
    """工具在每个 await 边界检查 cancel_event 与 deadline。"""

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="forbid")

    job_id: str | None = None
    session_id: str | None = None
    deadline: float | None = Field(
        default=None, description="Unix 时间戳（秒）；None 表示不设截止时间"
    )
    budget: BudgetState = Field(default_factory=BudgetState)
    cancel_event: asyncio.Event = Field(default_factory=asyncio.Event)
    force_refresh: bool = Field(default=False, description="跳过缓存读取（仍可写入）")
    cache: Any | None = None
    http: Any | None = None
    logger: Any | None = None

    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def is_expired(self) -> bool:
        return self.deadline is not None and time.time() >= self.deadline

    def stop_reason(self) -> str | None:
        """返回中断原因（CANCELLED / TIMEOUT），None 表示可继续。"""
        if self.is_cancelled():
            return CANCELLED
        if self.is_expired():
            return "TIMEOUT"
        return None
