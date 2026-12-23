"""置信度规则（确定性，覆盖模型给出的值；设计文档 §6.5）。

| 级别   | 规则（满足其一）                                        |
| high   | 有官方来源（官网/定价页）支撑，且有 ≥2 个独立来源一致  |
| medium | 有 1 个官方来源；或 ≥2 个非官方来源一致                |
| low    | 仅 1 个非官方来源；或所依赖来源缺失/partial；或为推断  |
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Confidence = Literal["high", "medium", "low"]

OFFICIAL_SOURCE_TYPES = frozenset({"official", "pricing"})


@dataclass(frozen=True)
class SourceMeta:
    """用于置信度计算的来源元数据。"""

    id: str
    source_type: str
    status: str  # ok / partial / unavailable / no_data
    url: str = ""


def compute_confidence(
    claim_type: str, citations: list[str], source_meta: dict[str, SourceMeta]
) -> Confidence:
    if claim_type == "inference":
        return "low"
    if not citations:
        return "low"

    metas = [source_meta.get(citation) for citation in citations]
    # 所依赖来源缺失或非完整状态（partial/unavailable/no_data）→ low
    if any(meta is None or meta.status != "ok" for meta in metas):
        return "low"

    valid_metas = [meta for meta in metas if meta is not None]
    distinct = len(set(citations))
    has_official = any(meta.source_type in OFFICIAL_SOURCE_TYPES for meta in valid_metas)

    if has_official and distinct >= 2:
        return "high"
    if has_official or distinct >= 2:
        return "medium"
    return "low"
