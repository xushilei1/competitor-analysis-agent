"""报告导出：Markdown / JSON / PDF（FR-014 / AC-034）。

- JSON：稳定 schema（含 `schema_version`，只增不减）；
- Markdown / PDF：内容与在线报告一致，包含来源 URL 与抓取时间；
- PDF：使用 fpdf2 + 系统 CJK 字体（Q-10 结论：不引入无头浏览器，降低部署镜像与内存开销）。
退出：若找不到可用 CJK 字体，PDF 会降级为仅保留 ASCII 字符（仍可打开）。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from app.schemas.report_v1 import Claim, ReportContentV1

_CJK_FONT_CANDIDATES = (
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simsun.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
)

_PDF_FONT_ENV = "PDF_CJK_FONT_PATH"


def _fmt_dt(value: Any) -> str:
    if value is None:
        return "—"
    iso = value.isoformat() if hasattr(value, "isoformat") else str(value)
    return iso


def _claim_line(claim: Claim) -> str:
    tag = "推断" if claim.claim_type == "inference" else "事实"
    conf = " [低置信度]" if claim.confidence == "low" else ""
    cites = ",".join(claim.citations)
    basis = f"（依据：{claim.basis}）" if claim.basis else ""
    return f"- [{tag}]{conf} {claim.statement} {cites}{basis}"


def render_json(content: ReportContentV1) -> dict[str, Any]:
    data = content.model_dump(mode="json")
    # 稳定契约：schema_version 必须位于顶层（FR-014）
    data["schema_version"] = content.schema_version
    return data


def render_markdown(content: ReportContentV1) -> str:
    sections = content.sections
    scope_names = {c.key: c.name for c in content.competitors}
    scope_names["main"] = content.subject.name

    def scope_name(key: str) -> str:
        return scope_names.get(key, key)

    lines: list[str] = []
    lines.append(f"# {content.subject.name} 竞品分析报告")
    lines.append("")
    lines.append(f"- 生成时间：{_fmt_dt(content.generated_at)}")
    lines.append(f"- schema_version：{content.schema_version}")
    lines.append(f"- 语言：{content.language}")
    if content.subject.website_url:
        lines.append(f"- 主产品官网：{content.subject.website_url}")
    if content.competitors:
        comp_line = "、".join(
            f"{c.name}（{c.website_url or '无官网'}）" for c in content.competitors
        )
        lines.append(f"- 对比竞品：{comp_line}")
    lines.append("")

    # 总览与定位
    lines.append("## 1. 总览与定位")
    if sections.overview is not None:
        lines.append(_claim_line(sections.overview.summary))
    else:
        lines.append("- 该报告未包含总览摘要。")
    if sections.positioning is not None:
        for item in sections.positioning.items:
            users = f"；目标用户：{'、'.join(item.target_users)}" if item.target_users else ""
            lines.append(
                f"- **{scope_name(item.scope_key)}**{users} — {item.statement} "
                f"[{','.join(item.citations)}]"
            )
    lines.append("")

    # 功能矩阵
    lines.append("## 2. 核心功能与差异点")
    if sections.features is not None and sections.features.matrix:
        scope_keys = ["main", *[c.key for c in content.competitors]]
        lines.append("| 功能 | 类目 | " + " | ".join(scope_name(k) for k in scope_keys) + " |")
        lines.append("| --- | --- | " + " | ".join("---" for _ in scope_keys) + " |")
        for row in sections.features.matrix:
            cells = [row.values.get(k, "unknown") for k in scope_keys]
            lines.append(f"| {row.feature} | {row.category} | " + " | ".join(cells) + " |")
    else:
        lines.append("- 数据不足：未抽取到可对比的功能信息。")
    lines.append("")

    # 定价对比
    lines.append("## 3. 定价与计费方式")
    if sections.pricing.plans:
        lines.append(
            "| 产品 | 档位 | 价格 | 货币 | 计费周期 | 单位 | 折合每席位/月 | 限制 | 试用 | 来源 |"
        )
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for plan in sections.pricing.plans:
            price = "未披露" if plan.price is None else f"{plan.price}"
            norm = "—" if plan.normalized_monthly_per_seat is None else f"{plan.normalized_monthly_per_seat:.2f}"
            trial = "未提及" if plan.trial is None else ("有" if plan.trial else "无")
            lines.append(
                f"| {scope_name(plan.scope_key)} | {plan.plan_name} | {price} | "
                f"{plan.currency or '—'} | {plan.billing_period or '—'} | {plan.unit or '—'} | "
                f"{norm} | {plan.limits or '—'} | {trial} | {','.join(plan.source_ids) or '—'} |"
            )
    else:
        lines.append("- 暂未获取到任何定价信息。")
    for note in sections.pricing.notes:
        lines.append(_claim_line(note))
    lines.append("")

    # 用户口碑
    lines.append("## 4. 用户口碑")
    if sections.reviews is not None and sections.reviews.items:
        for item in sections.reviews.items:
            rating = "未披露" if item.rating is None else f"{item.rating}/5"
            count = "未披露" if item.review_count is None else f"{item.review_count} 条"
            lines.append(f"### {scope_name(item.scope_key)}（{item.platform}）")
            lines.append(f"- 评分：{rating}（{count}）；来源：{','.join(item.source_ids) or '—'}")
            lines.append("- 好评主题：")
            for theme in item.pros or []:
                lines.append(f"  - {theme.theme}：{theme.excerpt} [{','.join(theme.citations)}]")
            if not item.pros:
                lines.append("  - 数据不足")
            lines.append("- 差评主题：")
            for theme in item.cons or []:
                lines.append(f"  - {theme.theme}：{theme.excerpt} [{','.join(theme.citations)}]")
            if not item.cons:
                lines.append("  - 数据不足")
    else:
        lines.append("- 数据不足：未获取到用户评论数据。")
    lines.append("")

    # 社交讨论
    lines.append("## 5. 社交讨论")
    if sections.social is not None and sections.social.items:
        for item in sections.social.items:
            lines.append(
                f"### {scope_name(item.scope_key)}（{item.platform}）"
            )
            lines.append(
                f"- 讨论量级：{item.mention_level}；情绪倾向：{item.sentiment}；"
                f"来源：{','.join(item.source_ids) or '—'}"
            )
            for topic in item.topics:
                lines.append(f"  - {topic.topic}：{topic.summary} [{','.join(topic.citations)}]")
            if not item.topics:
                lines.append("  - 数据不足")
    else:
        lines.append("- 数据不足：未获取到社交讨论数据。")
    lines.append("")

    # 优劣势
    lines.append("## 6. 各竞品优劣势")
    if sections.swot is not None and sections.swot.items:
        for item in sections.swot.items:
            lines.append(f"### {scope_name(item.scope_key)}")
            lines.append("- 优势：")
            for claim in item.strengths or []:
                lines.append("  " + _claim_line(claim))
            if not item.strengths:
                lines.append("  - 证据不足")
            lines.append("- 劣势：")
            for claim in item.weaknesses or []:
                lines.append("  " + _claim_line(claim))
            if not item.weaknesses:
                lines.append("  - 证据不足")
            if item.note:
                lines.append(f"- 说明：{item.note}")
    else:
        lines.append("- 数据不足：未生成优劣势总结。")
    lines.append("")

    # 差异化机会
    lines.append("## 7. 差异化机会与建议")
    if sections.opportunities:
        for index, opp in enumerate(sections.opportunities, start=1):
            lines.append(f"### {index}. {opp.title}")
            lines.append(_claim_line(opp))
    else:
        lines.append("- 数据不足：未生成差异化机会建议。")
    lines.append("")

    # 自定义维度
    if sections.custom_dimensions:
        lines.append("## 8. 自定义分析维度")
        for item in sections.custom_dimensions:
            lines.append(f"### {item.name}")
            if item.description:
                lines.append(f"- 维度描述：{item.description}")
            if item.data_sufficient:
                for claim in item.findings:
                    lines.append(_claim_line(claim))
            else:
                lines.append(f"- {item.note or '数据不足'}")
            if item.data_sufficient and item.note:
                lines.append(f"- 说明：{item.note}")
        lines.append("")

    # 数据覆盖
    lines.append("## 数据覆盖与来源清单")
    lines.append("### 数据覆盖")
    lines.append("| 产品 | 来源类型 | 平台 | 状态 | 页面 | 抓取时间 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for item in sections.coverage:
        lines.append(
            f"| {scope_name(item.scope_key)} | {item.source_type} | {item.platform} | "
            f"{item.status} | {item.url or '—'} | {_fmt_dt(item.fetched_at)} |"
        )
    lines.append("")
    lines.append("### 来源清单")
    for source in sections.sources:
        lines.append(
            f"- [{source.id}] {source.title or source.url} — {source.source_type}/{source.platform} "
            f"— {source.url}（抓取时间：{_fmt_dt(source.fetched_at)}）"
        )
    if not sections.sources:
        lines.append("- 暂无可用来源。")
    lines.append("")
    return "\n".join(lines)


def _find_cjk_font() -> str | None:
    env_path = os.getenv(_PDF_FONT_ENV, "").strip()
    candidates = ([env_path] if env_path else []) + list(_CJK_FONT_CANDIDATES)
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def _pdf_safe(text: str, cjk_enabled: bool) -> str:
    if cjk_enabled:
        return text
    return text.encode("latin-1", errors="replace").decode("latin-1")


def render_pdf(content: ReportContentV1) -> bytes:
    """把 Markdown 导出版本排版为 PDF（无头浏览器替代方案：fpdf2 + 系统字体）。"""
    from fpdf import FPDF

    font_path = _find_cjk_font()
    pdf = FPDF(format="A4", unit="mm")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()
    cjk_enabled = font_path is not None
    if font_path:
        # 使用 TrueType 字体以支持中文；.ttc 默认取第 0 个子字体
        try:
            pdf.add_font("report", "", font_path)
        except Exception:  # noqa: BLE001 — 字体不可用时降级
            cjk_enabled = False
            font_path = None
    font_family = "report" if cjk_enabled else "helvetica"
    pdf.set_font(font_family, size=11)

    markdown = render_markdown(content)
    for raw_line in markdown.splitlines():
        line = _pdf_safe(raw_line, cjk_enabled)
        if not line.strip():
            pdf.ln(2)
            continue
        if line.startswith("# "):
            pdf.set_font(font_family, size=16)
            pdf.multi_cell(0, 8, line[2:], new_x="LMARGIN", new_y="NEXT")
            pdf.set_font(font_family, size=11)
        elif line.startswith("## "):
            pdf.set_font(font_family, size=13)
            pdf.multi_cell(0, 7, line[3:], new_x="LMARGIN", new_y="NEXT")
            pdf.set_font(font_family, size=11)
        elif line.startswith("### "):
            pdf.set_font(font_family, size=12)
            pdf.multi_cell(0, 6, line[4:], new_x="LMARGIN", new_y="NEXT")
            pdf.set_font(font_family, size=11)
        else:
            pdf.multi_cell(0, 5.5, line, new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())
