"""来源编号（S01, S02…）的确定性分配：extract 与 synthesize 共用同一排序规则。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

_SOURCE_TYPE_ORDER = {"official": 0, "pricing": 1, "reviews": 2, "social": 3}
LABELED_STATUSES = frozenset({"ok", "partial"})


@dataclass(frozen=True)
class LabelInput:
    doc_id: str
    scope_key: str
    source_type: str
    platform: str
    url: str
    status: str


def assign_source_labels(items: Iterable[LabelInput], scope_order: list[str]) -> dict[str, str]:
    """返回 doc_id -> "S01" 映射；只给 ok/partial 来源编号。"""
    order = {key: index for index, key in enumerate(scope_order)}
    labeled = [item for item in items if item.status in LABELED_STATUSES]
    labeled.sort(
        key=lambda item: (
            order.get(item.scope_key, len(order)),
            _SOURCE_TYPE_ORDER.get(item.source_type, 99),
            item.platform,
            item.url,
            item.doc_id,
        )
    )
    return {item.doc_id: f"S{index:02d}" for index, item in enumerate(labeled, start=1)}
