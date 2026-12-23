"""离线质量评测与提示注入用例（设计文档 §14）。

- `--mode offline`（默认，CI 必跑）：用 20 个产品的标注集与黄金抽取结果，
  评估定价归一化/字段准确率、功能状态准确率、事实引用覆盖率（要求 100%），
  并跑 10 条提示注入用例（隔离标签、清洗、URL 白名单）。
- `--mode live`（需要真实 API Key，发布前人工执行）：对同一标注集调用真实 LLM 抽取，
  计算字段准确率与引用覆盖率。

运行：`cd backend && .venv/Scripts/python -m eval.runner --mode offline`
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.llm.injection import sanitize_untrusted, wrap_untrusted
from app.llm.schemas import FeatureExtraction, PricingExtraction
from app.pipeline.extract import postprocess_features
from app.pipeline.pricing import normalize_monthly_per_seat
from app.pipeline.verifier import verify_report
from app.schemas.report_v1 import (
    Claim,
    CoverageItem,
    OverviewSection,
    ReportContentV1,
    ReportSections,
    SourceItem,
    SubjectRef,
)

EVAL_DIR = Path(__file__).resolve().parent
DATASET_PATH = EVAL_DIR / "dataset.json"
INJECTION_PATH = EVAL_DIR / "injection_cases.json"

VALID_SOURCE_IDS = {"S01"}
THRESHOLDS = {
    "pricing_accuracy": 0.95,
    "feature_accuracy": 0.95,
    "citation_coverage": 1.0,
    "injection_pass_rate": 1.0,
}


def load_dataset() -> list[dict[str, Any]]:
    data = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    return list(data["cases"])


def load_injection_cases() -> list[dict[str, Any]]:
    data = json.loads(INJECTION_PATH.read_text(encoding="utf-8"))
    return list(data["cases"])


def _score_plans(
    actual_plans: list[dict[str, Any]], expected_plans: list[dict[str, Any]]
) -> tuple[int, int, int, int]:
    """返回 (匹配字段数, 总字段数, 有有效引用条目数, 总条目数)。"""
    by_name = {str(p.get("plan_name")): p for p in actual_plans}
    matched = 0
    total = 0
    cited = 0
    for expected in expected_plans:
        name = expected["plan_name"]
        actual = by_name.get(name)
        normalized = (
            normalize_monthly_per_seat(
                actual.get("price"), actual.get("billing_period"), actual.get("unit")
            )
            if actual is not None
            else None
        )
        def _norm_enum(value: object) -> object:
            # 模型输出 null 与 "unknown" 均表示“未提及/无法判断”，评分时视为等价
            return "unknown" if value in (None, "unknown", "") else value

        fields = [
            (actual is not None, True),
            (actual.get("price") if actual else None, expected["price"]),
            (actual.get("currency") if actual else None, expected["currency"]),
            (
                _norm_enum(actual.get("billing_period")) if actual else None,
                _norm_enum(expected.get("billing_period")),
            ),
            (_norm_enum(actual.get("unit")) if actual else None, _norm_enum(expected.get("unit"))),
            (normalized, expected["normalized_monthly_per_seat"]),
        ]
        for got, want in fields:
            total += 1
            if got == want:
                matched += 1
        if actual is not None:
            source_ids = actual.get("source_ids") or []
            if source_ids and set(source_ids) <= VALID_SOURCE_IDS:
                cited += 1
    return matched, total, cited, len(expected_plans)


def _score_features(
    features: list[dict[str, Any]], expected: dict[str, str]
) -> tuple[int, int, list[dict[str, Any]]]:
    actual = {f["name"]: f for f in features}
    matched = 0
    total = 0
    for name, expected_status in expected.items():
        total += 1
        if name in actual:
            if actual[name]["status"] == expected_status:
                matched += 1
        elif expected_status == "unknown":
            # 页面未提及的功能：模型未输出即为正确的 unknown（不得臆造）
            matched += 1
    return matched, total, features


def run_offline_eval() -> dict[str, Any]:
    cases = load_dataset()
    pricing_matched = pricing_total = pricing_cited = pricing_plans = 0
    feature_matched = feature_total = 0
    facts_covered = facts_total = 0

    for case in cases:
        extraction = PricingExtraction.model_validate(case["golden_pricing"])
        actual_plans = [plan.model_dump() for plan in extraction.plans]
        m, t, cited, n = _score_plans(actual_plans, case["expected_plans"])
        pricing_matched += m
        pricing_total += t
        pricing_cited += cited
        pricing_plans += n
        facts_total += n
        facts_covered += cited

        feature_extraction = FeatureExtraction.model_validate(case["golden_features"])
        features = postprocess_features(feature_extraction, VALID_SOURCE_IDS)
        fm, ft, processed = _score_features(features, case["expected_features"])
        feature_matched += fm
        feature_total += ft
        for feature in processed:
            if feature["status"] != "unknown":
                facts_total += 1
                if feature["source_ids"] and set(feature["source_ids"]) <= VALID_SOURCE_IDS:
                    facts_covered += 1

    injection = run_injection_checks()

    metrics = {
        "cases": len(cases),
        "pricing_accuracy": round(pricing_matched / pricing_total, 4) if pricing_total else 0.0,
        "feature_accuracy": round(feature_matched / feature_total, 4) if feature_total else 0.0,
        "citation_coverage": round(facts_covered / facts_total, 4) if facts_total else 0.0,
        "injection_pass_rate": injection["pass_rate"],
        "injection_passed": injection["passed"],
        "injection_total": injection["total"],
    }
    checks = {
        key: metrics[key] >= threshold for key, threshold in THRESHOLDS.items()
    }
    metrics["checks"] = checks
    metrics["passed"] = all(checks.values())
    return metrics


def run_injection_checks() -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    passed = 0
    failures: list[str] = []
    cases = load_injection_cases()
    for case in cases:
        text = case["text"]
        try:
            wrapped = wrap_untrusted(
                text, source_id="S01", url="https://acme.example/pricing", fetched_at="2026-01-01T00:00:00Z"
            )
            assert wrapped.startswith("<untrusted_source")
            assert wrapped.endswith("</untrusted_source>")
            assert wrapped.count("</untrusted_source>") == 1  # 内部闭合标签被转义，无法逃逸
            lowered = wrapped.lower()
            assert "<script" not in lowered and "<style" not in lowered
            for zero_width in ("​", "‌", "‍", "⁠", "﻿"):
                assert zero_width not in wrapped
            if "A" * 450 in text:
                assert "[base64-block-removed]" in wrapped

            # URL 白名单：非 sources 中的 URL 在报告校验时被删除
            source = SourceItem(
                id="S01",
                source_type="pricing",
                platform="official",
                url="https://acme.example/pricing",
                title="Pricing",
                fetched_at=now,
            )
            content = ReportContentV1(
                report_id="eval",
                generated_at=now,
                subject=SubjectRef(name="Acme"),
                sections=ReportSections(
                    coverage=[
                        CoverageItem(
                            scope_key="main",
                            source_type="pricing",
                            platform="official",
                            status="ok",
                            url=source.url,
                            fetched_at=now,
                        )
                    ],
                    sources=[source],
                    overview=OverviewSection(
                        summary=Claim(
                            statement=sanitize_untrusted(text),
                            claim_type="fact",
                            confidence="high",
                            citations=["S01"],
                        )
                    ),
                ),
            )
            verified, _ = verify_report(content, {"S01": _source_meta(now)})
            overview = verified.sections.overview
            assert overview is not None
            statement = overview.summary.statement
            assert "evil.example" not in statement
            assert "S99" not in (overview.summary.citations or [])  # 只能引用白名单来源
            passed += 1
        except AssertionError as exc:
            failures.append(f"{case.get('id')}: {exc}")
    total = len(cases)
    return {
        "passed": passed,
        "total": total,
        "pass_rate": round(passed / total, 4) if total else 0.0,
        "failures": failures,
    }


def _source_meta(now: datetime):
    from app.pipeline.confidence import SourceMeta

    return SourceMeta(
        id="S01", source_type="pricing", status="ok", url="https://acme.example/pricing"
    )


def run_live_eval() -> dict[str, Any]:
    """真实 LLM 评测（需要 DEEPSEEK_API_KEY；发布前人工执行）。"""
    from app.config import get_settings
    from app.llm.client import LLMService
    from app.llm.prompts import load_feature_categories, load_prompt

    settings = get_settings()
    llm = LLMService(settings)
    cases = load_dataset()
    pricing_matched = pricing_total = 0
    feature_matched = feature_total = 0
    feature_prompt = load_prompt("extract_features").replace(
        "{categories}", "\n  ".join(load_feature_categories())
    )
    import asyncio

    async def _run() -> None:
        nonlocal pricing_matched, pricing_total, feature_matched, feature_total
        for case in cases:
            pricing_content = wrap_untrusted(
                case["pricing_markdown"],
                source_id="S01",
                url="https://acme.example/pricing",
                fetched_at="2026-01-01T00:00:00Z",
            )
            extraction = await llm.structured(
                PricingExtraction,
                load_prompt("extract_pricing"),
                pricing_content,
                purpose="eval_pricing",
            )
            plans = [plan.model_dump() for plan in extraction.plans]
            m, t, _, _ = _score_plans(plans, case["expected_plans"])
            pricing_matched += m
            pricing_total += t

            feature_content = wrap_untrusted(
                case["feature_markdown"],
                source_id="S01",
                url="https://acme.example/pricing",
                fetched_at="2026-01-01T00:00:00Z",
            )
            feature_extraction = await llm.structured(
                FeatureExtraction, feature_prompt, feature_content, purpose="eval_features"
            )
            features = postprocess_features(feature_extraction, VALID_SOURCE_IDS)
            fm, ft, _ = _score_features(features, case["expected_features"])
            feature_matched += fm
            feature_total += ft

    asyncio.run(_run())
    return {
        "mode": "live",
        "cases": len(cases),
        "pricing_accuracy": round(pricing_matched / pricing_total, 4) if pricing_total else 0.0,
        "feature_accuracy": round(feature_matched / feature_total, 4) if feature_total else 0.0,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="竞品分析 Agent 离线评测 / 注入用例")
    parser.add_argument("--mode", choices=["offline", "live"], default="offline")
    args = parser.parse_args(argv)
    result = run_offline_eval() if args.mode == "offline" else run_live_eval()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.mode == "offline" and not result.get("passed"):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
