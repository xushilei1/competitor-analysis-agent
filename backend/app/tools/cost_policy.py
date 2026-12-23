"""成本护栏阈值（设计文档 §6.8）。

- ≥ 70%：进入降级 —— 评论/社交样本量减半（平台数减半）；
- ≥ 90%：剩余未开始的非核心单元（social → reviews）标记为 unavailable（error_code=cost_budget），
  继续完成已开始单元与撰写；
- 任何降级都体现在 coverage，不静默发生。
"""

from __future__ import annotations

from app.tools.context import BudgetState

DEGRADE_RATIO = 0.70
SKIP_NONCORE_RATIO = 0.90
NONCORE_SOURCE_TYPES = ("social", "reviews")


def is_degraded(budget: BudgetState) -> bool:
    return budget.limit_usd > 0 and budget.ratio >= DEGRADE_RATIO


def should_skip_noncore(budget: BudgetState, source_type: str) -> bool:
    return (
        budget.limit_usd > 0
        and budget.ratio >= SKIP_NONCORE_RATIO
        and source_type in NONCORE_SOURCE_TYPES
    )


def cost_budget_ratio(budget: BudgetState) -> float:
    return budget.ratio if budget.limit_usd > 0 else 0.0
