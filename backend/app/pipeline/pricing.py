"""定价归一化（确定性，不经 LLM；设计文档 §6.4，AC-015）。

将不同计费周期/计价单位换算为可比的 `normalized_monthly_per_seat`：
- year → ÷12；month 保持不变；
- 仅 unit == "seat" 时给出每席位月价；flat / usage / unknown 不参与每席位比较，返回 None；
- 不做实时汇率换算，保留原始 price/currency/billing_period/unit。
"""

from __future__ import annotations

from typing import Any


def normalize_monthly_per_seat(
    price: float | None, billing_period: str | None, unit: str | None
) -> float | None:
    if price is None or price < 0:
        return None
    if billing_period not in (None, "month", "year"):
        return None
    if unit != "seat":
        return None
    monthly = price / 12 if billing_period == "year" else price
    return round(monthly, 2)


def normalize_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """返回补全归一化字段的新 plan 字典（不修改入参）。"""
    normalized = dict(plan)
    normalized["normalized_monthly_per_seat"] = normalize_monthly_per_seat(
        plan.get("price"),
        plan.get("billing_period"),
        plan.get("unit"),
    )
    return normalized
