"""定价归一化（确定性，AC-015 基础）。"""

from __future__ import annotations

import pytest

from app.pipeline.pricing import normalize_monthly_per_seat, normalize_plan


@pytest.mark.parametrize(
    ("price", "period", "unit", "expected"),
    [
        (10.0, "month", "seat", 10.0),
        (120.0, "year", "seat", 10.0),
        (99.0, "year", "seat", 8.25),
        (10.0, None, "seat", 10.0),
        (50.0, "month", "flat", None),
        (0.003, "month", "usage", None),
        (10.0, "one_time", "seat", None),
        (10.0, "custom", "seat", None),
        (10.0, "month", "unknown", None),
        (10.0, "month", None, None),
        (None, "month", "seat", None),
        (-1.0, "month", "seat", None),
    ],
)
def test_normalize_monthly_per_seat(price, period, unit, expected) -> None:
    assert normalize_monthly_per_seat(price, period, unit) == expected


def test_normalize_plan_preserves_original_fields() -> None:
    plan = {
        "plan_name": "Pro",
        "price": 120.0,
        "currency": "USD",
        "billing_period": "year",
        "unit": "seat",
        "limits": "10 seats",
        "trial": True,
        "source_ids": ["S01"],
    }
    normalized = normalize_plan(plan)
    assert normalized["normalized_monthly_per_seat"] == 10.0
    assert normalized["price"] == 120.0
    assert normalized["currency"] == "USD"
    assert normalized["billing_period"] == "year"
    assert normalized["unit"] == "seat"
    assert "normalized_monthly_per_seat" not in plan  # 不修改入参
