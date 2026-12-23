"""报告校验器（CitationVerifier / 引用完整性，设计文档 §6.5，AC-017 / 019 / 021 / 022 / 023）。

- 每条 fact 必须有 ≥1 个有效 citations（存在于 sources 且 url / fetched_at 齐全）；
- inference 必须有 citations 或 basis（引用已存在事实作为依据）；
- 模型输出中不在 sources 中的 URL 被删除；
- 置信度由 confidence.py 按规则重算，覆盖模型输出；
- features：无证据的单元格强制为 unknown（AC-016）；
- swot：证据不足 3 条时显式写入“证据不足”说明（AC-018）；
- 校验失败抛出 ValidationError，由编排层按 `ERR_REPORT_SCHEMA_INVALID` 处理。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pydantic import ValidationError

from app.pipeline.confidence import SourceMeta, compute_confidence
from app.schemas.report_v1 import (
    Claim,
    FeatureMatrixRow,
    Opportunity,
    ReportContentV1,
    ReviewTheme,
    SocialTopic,
)

_URL_RE = re.compile(r"https?://[^\s<>\"'）)】\]]+")


@dataclass
class VerifyStats:
    dropped_claims: int = 0
    removed_urls: int = 0


class _Scrubber:
    def __init__(self, allowed_urls: set[str]) -> None:
        self.allowed_urls = allowed_urls
        self.stats = VerifyStats()

    def text(self, value: str) -> str:
        def _replace(match: re.Match[str]) -> str:
            url = match.group(0).rstrip(".,;:")
            if url in self.allowed_urls:
                return match.group(0)
            self.stats.removed_urls += 1
            return ""

        cleaned = _URL_RE.sub(_replace, value)
        return re.sub(r"\s{2,}", " ", cleaned).strip()

    def claim(
        self,
        *,
        statement: str,
        claim_type: str,
        citations: list[str],
        basis: str | None,
        valid_ids: set[str],
        source_meta: dict[str, SourceMeta],
    ) -> tuple[str, str, list[str], str | None, str] | None:
        """返回清理后的 (statement, claim_type, citations, basis, confidence)，无效时返回 None。"""
        cleaned_statement = self.text(statement)
        cleaned_basis = self.text(basis) if basis else None
        valid_citations = [c for c in citations if c in valid_ids]

        if not cleaned_statement:
            return None
        if claim_type == "fact":
            if not valid_citations:
                return None
        elif claim_type == "inference":
            if not valid_citations and not cleaned_basis:
                return None
        else:
            return None

        # 置信度以规则重算，模型给出的 confidence 一律忽略
        confidence = compute_confidence(claim_type, valid_citations, source_meta)
        return cleaned_statement, claim_type, valid_citations, cleaned_basis, confidence

    def to_claim(self, claim: Claim, valid_ids: set[str], source_meta: dict[str, SourceMeta]) -> Claim | None:
        result = self.claim(
            statement=claim.statement,
            claim_type=claim.claim_type,
            citations=claim.citations,
            basis=claim.basis,
            valid_ids=valid_ids,
            source_meta=source_meta,
        )
        if result is None:
            self.stats.dropped_claims += 1
            return None
        statement, claim_type, citations, basis, confidence = result
        return Claim(
            statement=statement,
            claim_type=claim_type,  # type: ignore[arg-type]
            confidence=confidence,  # type: ignore[arg-type]
            citations=citations,
            basis=basis,
        )

    def theme(
        self, theme: ReviewTheme, valid_ids: set[str]
    ) -> ReviewTheme | None:
        citations = [c for c in theme.citations if c in valid_ids]
        if not citations:
            self.stats.dropped_claims += 1
            return None
        return ReviewTheme(
            theme=self.text(theme.theme)[:200],
            excerpt=self.text(theme.excerpt)[:300],
            citations=citations,
        )

    def topic(self, topic: SocialTopic, valid_ids: set[str]) -> SocialTopic | None:
        citations = [c for c in topic.citations if c in valid_ids]
        if not citations:
            self.stats.dropped_claims += 1
            return None
        return SocialTopic(
            topic=self.text(topic.topic)[:200],
            summary=self.text(topic.summary)[:500],
            citations=citations,
        )


def _clean_claims(
    scrubber: _Scrubber,
    claims: list[Claim],
    valid_ids: set[str],
    source_meta: dict[str, SourceMeta],
) -> list[Claim]:
    result: list[Claim] = []
    for claim in claims:
        cleaned = scrubber.to_claim(claim, valid_ids, source_meta)
        if cleaned is not None:
            result.append(cleaned)
    return result


def verify_report(
    content: ReportContentV1,
    sources_meta: dict[str, SourceMeta],
) -> tuple[ReportContentV1, VerifyStats]:
    """校验并规范化报告；输入应为已完成契约字段填充的报告内容。"""
    verified = content.model_copy(deep=True)
    sections = verified.sections

    valid_ids = {s.id for s in sections.sources if s.url and s.fetched_at is not None}
    allowed_urls = {s.url for s in sections.sources if s.url}
    scrubber = _Scrubber(allowed_urls)

    valid_scopes = {"main"} | {c.key for c in verified.competitors}

    # ---- overview
    if sections.overview is not None:
        cleaned = scrubber.to_claim(sections.overview.summary, valid_ids, sources_meta)
        if cleaned is None:
            sections.overview = None
        else:
            sections.overview.summary = cleaned

    # ---- positioning
    if sections.positioning is not None:
        kept_items = []
        for item in sections.positioning.items:
            if item.scope_key not in valid_scopes:
                scrubber.stats.dropped_claims += 1
                continue
            result = scrubber.claim(
                statement=item.statement,
                claim_type=item.claim_type,
                citations=item.citations,
                basis=None,
                valid_ids=valid_ids,
                source_meta=sources_meta,
            )
            if result is None:
                scrubber.stats.dropped_claims += 1
                continue
            statement, claim_type, citations, _, confidence = result
            item.statement = statement
            item.claim_type = claim_type  # type: ignore[assignment]
            item.citations = citations
            item.confidence = confidence  # type: ignore[assignment]
            kept_items.append(item)
        sections.positioning.items = kept_items

    # ---- features：无证据 → unknown；scope 补全；证据只保留有效来源
    if sections.features is not None:
        scope_keys = [c.key for c in verified.competitors]
        ordered_scopes = ["main", *scope_keys]
        cleaned_rows: list[FeatureMatrixRow] = []
        category_set: list[str] = []
        for row in sections.features.matrix:
            feature_name = scrubber.text(row.feature)[:200]
            if not feature_name:
                continue
            values: dict = {}
            evidence: dict = {}
            for scope_key in ordered_scopes:
                raw_status = row.values.get(scope_key, "unknown")
                cites = [c for c in (row.evidence.get(scope_key) or []) if c in valid_ids]
                if not cites:
                    values[scope_key] = "unknown"
                    evidence[scope_key] = []
                else:
                    values[scope_key] = raw_status if raw_status in (
                        "supported",
                        "partial",
                        "unsupported",
                        "unknown",
                    ) else "unknown"
                    evidence[scope_key] = cites
            if row.category not in category_set:
                category_set.append(row.category)
            cleaned_rows.append(
                FeatureMatrixRow(
                    feature=feature_name,
                    category=row.category,
                    values=values,  # type: ignore[arg-type]
                    evidence=evidence,
                )
            )
        sections.features.matrix = cleaned_rows
        sections.features.categories = category_set

    # ---- pricing notes
    sections.pricing.notes = _clean_claims(
        scrubber, sections.pricing.notes, valid_ids, sources_meta
    )

    # ---- reviews
    if sections.reviews is not None:
        kept_reviews = []
        for item in sections.reviews.items:
            if item.scope_key not in valid_scopes:
                scrubber.stats.dropped_claims += 1
                continue
            pros = [t for t in (scrubber.theme(t, valid_ids) for t in item.pros) if t]
            cons = [t for t in (scrubber.theme(t, valid_ids) for t in item.cons) if t]
            item.pros = pros
            item.cons = cons
            kept_reviews.append(item)
        sections.reviews.items = kept_reviews

    # ---- social
    if sections.social is not None:
        kept_social = []
        for item in sections.social.items:
            if item.scope_key not in valid_scopes:
                scrubber.stats.dropped_claims += 1
                continue
            item.topics = [t for t in (scrubber.topic(t, valid_ids) for t in item.topics) if t]
            kept_social.append(item)
        sections.social.items = kept_social

    # ---- swot：所有 scope 都有条目；不足 3 条如实说明
    if sections.swot is not None:
        existing = {item.scope_key: item for item in sections.swot.items}
        ordered_swot = []
        for scope_key in ["main", *[c.key for c in verified.competitors]]:
            item = existing.get(scope_key)
            if item is None:
                from app.schemas.report_v1 import SwotItem

                item = SwotItem(scope_key=scope_key, note="证据不足：未获取到该产品的足够信息")
                ordered_swot.append(item)
                continue
            item.strengths = _clean_claims(scrubber, item.strengths, valid_ids, sources_meta)
            item.weaknesses = _clean_claims(scrubber, item.weaknesses, valid_ids, sources_meta)
            if len(item.strengths) < 3 or len(item.weaknesses) < 3:
                note = item.note or ""
                if verified.language == "en":
                    insuff = (
                        f"Insufficient evidence: only {len(item.strengths)} strength(s) and "
                        f"{len(item.weaknesses)} weakness(es) could be verified; "
                        "nothing was inferred to fill the gap"
                    )
                else:
                    insuff = (
                        f"证据不足：当前仅获得 {len(item.strengths)} 条优势、{len(item.weaknesses)} 条劣势的可靠证据，"
                        "不足 3 条的部分不做补充推测"
                    )
                item.note = f"{note}；{insuff}" if note and insuff not in note else insuff
            ordered_swot.append(item)
        sections.swot.items = ordered_swot

    # ---- opportunities
    if sections.opportunities is not None:
        kept_opportunities: list[Opportunity] = []
        for opportunity in sections.opportunities:
            result = scrubber.claim(
                statement=opportunity.statement,
                claim_type=opportunity.claim_type,
                citations=opportunity.citations,
                basis=opportunity.basis,
                valid_ids=valid_ids,
                source_meta=sources_meta,
            )
            if result is None:
                scrubber.stats.dropped_claims += 1
                continue
            statement, claim_type, citations, basis, confidence = result
            title = scrubber.text(opportunity.title)[:200]
            if not title:
                scrubber.stats.dropped_claims += 1
                continue
            kept_opportunities.append(
                Opportunity(
                    title=title,
                    statement=statement,
                    claim_type=claim_type,  # type: ignore[arg-type]
                    confidence=confidence,  # type: ignore[arg-type]
                    citations=citations,
                    basis=basis,
                )
            )
        sections.opportunities = kept_opportunities

    # ---- custom dimensions（FR-016）：结论同样需有效引用；无有效结论 → 数据不足
    if sections.custom_dimensions is not None:
        for item in sections.custom_dimensions:
            item.name = scrubber.text(item.name)[:200] or item.name
            cleaned = _clean_claims(scrubber, item.findings, valid_ids, sources_meta)
            item.findings = cleaned
            if not cleaned:
                item.data_sufficient = False
                if not item.note:
                    item.note = (
                        "Insufficient data: no evidence found in collected sources for this dimension"
                        if verified.language == "en"
                        else "数据不足：已采集来源中未找到可支撑该维度的信息"
                    )
            elif not item.note:
                item.note = None

    # 最终 schema 校验（失败抛 pydantic.ValidationError）
    return ReportContentV1.model_validate(verified.model_dump(mode="json")), scrubber.stats


__all__ = ["SourceMeta", "VerifyStats", "verify_report", "ValidationError"]
