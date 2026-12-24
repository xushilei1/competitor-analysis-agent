"""M2 集成测试：四类来源采集 → 四类抽取 → 撰写与校验 → 持久化 → API 全流程（Fake 工具 + Fake LLM）。"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.config import Settings
from app.db import create_engine_and_sessionmaker
from app.llm.client import LLMService
from app.llm.prompts import PROMPT_VERSION
from app.llm.providers.deepseek import LLMResponse
from app.models import (
    AnalysisJob,
    AnonymousSession,
    ExtractionRecord,
    JobEvent,
    Report,
    ReportLink,
    SourceDocument,
)
from app.pipeline.orchestrator import JobOrchestrator
from app.schemas.jobs import JobCreateRequest
from app.services import jobs as job_service
from app.services import tokens as token_service
from app.tools.registry import ToolDef
from app.utils.ids import uuid7
from app.worker import claim_next_job

from tests.fakes import (
    FakeFetchTool,
    FakeReviewsTool,
    FakeSocialTool,
    ScriptedProvider,
    fake_registry,
)
from tests.test_llm_service import FakeProvider

ACME = {"name": "Acme", "website_url": "https://acme.example"}
BETA = {"name": "Beta", "website_url": "https://beta.example"}


def _job_payload(competitors: list[dict] | None = None) -> JobCreateRequest:
    return JobCreateRequest.model_validate(
        {
            "product": ACME,
            "competitors": competitors if competitors is not None else [BETA],
            "options": {"language": "zh"},
        }
    )


async def _create_job(sm, payload: JobCreateRequest | None = None, key: str = "idem-1", settings: Settings | None = None):
    async with sm() as session:
        anon = AnonymousSession(
            id=uuid7(),
            session_token_hash=token_service.hash_token(f"sess-{key}"),
            last_seen_at=datetime.now(timezone.utc),
        )
        session.add(anon)
        await session.flush()
        job, token, duplicate = await job_service.create_job(
            session,
            session_id=anon.id,
            ip_hash="ip-hash",
            payload=payload or _job_payload(),
            idempotency_key=key,
            settings=settings,
        )
        return job.id, token, duplicate, anon.id


def _orchestrator(
    settings: Settings,
    sm,
    *,
    fetch_tool: ToolDef | None = None,
    reviews_tool: ToolDef | None = None,
    social_tool: ToolDef | None = None,
) -> JobOrchestrator:
    return JobOrchestrator(
        settings,
        sm,
        fake_registry(fetch_tool, reviews_tool, social_tool),
        LLMService(settings, ScriptedProvider()),  # type: ignore[arg-type]
    )


async def _run_claimed_job(
    settings: Settings,
    fetch_tool: ToolDef | None = None,
    reviews_tool: ToolDef | None = None,
    social_tool: ToolDef | None = None,
) -> str | None:
    engine, sm = create_engine_and_sessionmaker(settings)
    try:
        orchestrator = _orchestrator(
            settings, sm, fetch_tool=fetch_tool, reviews_tool=reviews_tool, social_tool=social_tool
        )
        claimed = await claim_next_job(sm)
        if claimed is not None:
            await orchestrator.run_job(claimed)
        return claimed
    finally:
        await engine.dispose()


async def _run_job_by_id(
    settings: Settings,
    job_id: str,
    fetch_tool: ToolDef | None = None,
    reviews_tool: ToolDef | None = None,
    social_tool: ToolDef | None = None,
) -> None:
    engine, sm = create_engine_and_sessionmaker(settings)
    try:
        async with sm() as session:
            job = await session.get(AnalysisJob, job_id)
            assert job is not None and job.status == "queued"
            job.status = "running"
            job.started_at = datetime.now(timezone.utc)
            await session.commit()
        orchestrator = _orchestrator(
            settings, sm, fetch_tool=fetch_tool, reviews_tool=reviews_tool, social_tool=social_tool
        )
        await orchestrator.run_job(job_id)
    finally:
        await engine.dispose()


async def test_pipeline_success_end_to_end(app, settings: Settings) -> None:
    engine, sm = create_engine_and_sessionmaker(settings)
    try:
        job_id, job_token, duplicate, _ = await _create_job(sm)
        assert duplicate is False and job_token
    finally:
        await engine.dispose()

    assert await _run_claimed_job(settings) == job_id

    engine, sm = create_engine_and_sessionmaker(settings)
    try:
        async with sm() as session:
            job = await session.get(AnalysisJob, job_id)
            assert job is not None
            assert job.status == "succeeded"
            assert job.stage == "persist"
            assert job.finished_at is not None
            assert job.progress_json["percent"] == 100.0

            source_rows = list(
                await session.scalars(select(SourceDocument).where(SourceDocument.job_id == job_id))
            )
            # 每个 scope：official 1 + pricing 1 + reviews 1 + social 2 = 5；共 2 个 scope
            assert len(source_rows) == 10
            assert all(row.status == "ok" for row in source_rows)
            assert all(row.url and row.fetched_at for row in source_rows)
            assert {r.source_type for r in source_rows} == {"official", "pricing", "reviews", "social"}

            records = list(
                await session.scalars(
                    select(ExtractionRecord).where(ExtractionRecord.job_id == job_id)
                )
            )
            assert len(records) == 8  # 2 个 scope × 4 个字段组
            assert all(r.status == "ok" and r.prompt_version == PROMPT_VERSION for r in records)
            for record in records:
                if record.field_group == "pricing":
                    for plan in record.payload_json["plans"]:
                        assert "S99" not in plan["source_ids"]
                        assert plan["source_ids"]
            features_record = next(
                (r for r in records if r.scope_key == "main" and r.field_group == "features"), None
            )
            assert features_record is not None
            offline = next(
                f for f in features_record.payload_json["features"] if f["name"] == "Offline mode"
            )
            assert offline["status"] == "unknown"  # 无证据 → unknown（AC-016）

            report = await session.scalar(select(Report).where(Report.job_id == job_id))
            assert report is not None and report.status == "active"
            content = report.content_json
            assert content["schema_version"] == "1.0"
            sections = content["sections"]

            # pricing
            plans = sections["pricing"]["plans"]
            assert len(plans) == 4
            by_scope: dict[str, list[dict]] = {}
            for plan in plans:
                by_scope.setdefault(plan["scope_key"], []).append(plan)
            starter = next(p for p in by_scope["main"] if p["plan_name"] == "Starter")
            team = next(p for p in by_scope["main"] if p["plan_name"] == "Team")
            assert starter["normalized_monthly_per_seat"] == 10.0
            assert team["normalized_monthly_per_seat"] == 10.0
            source_ids = {s["id"] for s in sections["sources"]}
            assert len(source_ids) == 10
            for plan in plans:
                assert set(plan["source_ids"]) <= source_ids

            # features 矩阵
            features = sections["features"]
            assert len(features["categories"]) >= 5  # AC-018
            matrix = {row["feature"]: row for row in features["matrix"]}
            assert matrix["Offline mode"]["values"] == {"main": "unknown", "c1": "unknown"}
            assert matrix["Real-time collaboration"]["values"]["main"] == "supported"
            assert matrix["API access"]["evidence"]["main"]

            # reviews
            reviews = sections["reviews"]["items"]
            assert len(reviews) == 2
            main_review = next(r for r in reviews if r["scope_key"] == "main")
            assert main_review["rating"] == 4.5 and main_review["review_count"] == 1200
            assert len(main_review["pros"]) == 1  # S99 主题被丢弃
            assert main_review["pros"][0]["excerpt"].endswith("…")  # 截断至 25 词
            assert len(main_review["pros"][0]["excerpt"].split()) <= 26
            assert all(c in source_ids for t in main_review["pros"] + main_review["cons"] for c in t["citations"])

            # social
            social = sections["social"]["items"]
            assert len(social) == 2
            assert social[0]["mention_level"] == "medium" and social[0]["sentiment"] == "mixed"
            assert social[0]["topics"][0]["citations"]

            # narrative 章节 + 校验器
            overview = sections["overview"]["summary"]
            assert overview["claim_type"] == "fact"
            assert "evil.example" not in overview["statement"]  # 非白名单 URL 被删除
            assert set(overview["citations"]) <= source_ids
            assert overview["confidence"] in ("high", "medium", "low")

            swot_items = {item["scope_key"]: item for item in sections["swot"]["items"]}
            assert set(swot_items) == {"main", "c1"}
            assert len(swot_items["main"]["strengths"]) == 3
            assert len(swot_items["main"]["weaknesses"]) == 2
            assert "证据不足" in swot_items["main"]["note"]  # AC-018 不足时如实说明

            opportunities = sections["opportunities"]
            assert len(opportunities) == 3  # 第 4 条因无效引用被丢弃
            assert all(o["claim_type"] == "inference" for o in opportunities)
            assert all(o["citations"] and set(o["citations"]) <= source_ids for o in opportunities)
            assert all(o["confidence"] == "low" for o in opportunities)  # 推断恒为 low

            coverage = sections["coverage"]
            assert len(coverage) == 10

            link = await session.scalar(
                select(ReportLink).where(ReportLink.report_id == report.id, ReportLink.kind == "access")
            )
            assert link is not None and link.token_plain
            assert link.token_hash == token_service.hash_token(link.token_plain)
            manage_link = await session.scalar(
                select(ReportLink).where(ReportLink.report_id == report.id, ReportLink.kind == "manage")
            )
            assert manage_link is not None and manage_link.token_plain

            events = list(
                await session.scalars(
                    select(JobEvent).where(JobEvent.job_id == job_id).order_by(JobEvent.seq)
                )
            )
            event_types = [e.event_type for e in events]
            assert "stage" in event_types and "progress" in event_types and "done" in event_types
            assert events[-1].event_type == "done"
            assert [e.seq for e in events] == list(range(1, len(events) + 1))
    finally:
        await engine.dispose()


async def test_pipeline_partial_success_when_sources_unavailable(app, settings: Settings) -> None:
    engine, sm = create_engine_and_sessionmaker(settings)
    try:
        job_id, _, _, _ = await _create_job(sm, key="idem-partial")
    finally:
        await engine.dispose()

    await _run_job_by_id(
        settings,
        job_id,
        fetch_tool=FakeFetchTool(fail_for="beta"),
        social_tool=FakeSocialTool(only_x_unavailable=True),
    )

    engine, sm = create_engine_and_sessionmaker(settings)
    try:
        async with sm() as session:
            job = await session.get(AnalysisJob, job_id)
            assert job is not None and job.status == "partial_success"

            source_rows = list(
                await session.scalars(select(SourceDocument).where(SourceDocument.job_id == job_id))
            )
            beta_pricing = [
                r for r in source_rows if r.scope_key == "c1" and r.source_type == "pricing"
            ]
            assert len(beta_pricing) == 1 and beta_pricing[0].status == "unavailable"
            x_rows = [r for r in source_rows if r.platform == "x"]
            assert len(x_rows) == 2 and all(r.status == "unavailable" for r in x_rows)

            records = list(
                await session.scalars(
                    select(ExtractionRecord).where(
                        ExtractionRecord.job_id == job_id, ExtractionRecord.scope_key == "c1"
                    )
                )
            )
            by_group = {r.field_group: r for r in records}
            assert by_group["pricing"].status == "failed"
            assert by_group["pricing"].error_code == "NO_PRICING_SOURCE"
            assert by_group["features"].status == "failed"
            assert by_group["reviews"].status == "ok"
            assert by_group["social"].status == "ok"

            report = await session.scalar(select(Report).where(Report.job_id == job_id))
            assert report is not None
            content = report.content_json
            plans = content["sections"]["pricing"]["plans"]
            assert {p["scope_key"] for p in plans} == {"main"}  # 不编造竞品价格
            coverage = content["sections"]["coverage"]
            c1_pricing = [c for c in coverage if c["scope_key"] == "c1" and c["source_type"] == "pricing"]
            assert c1_pricing[0]["status"] == "unavailable"
            # 报告仍包含全部章节（AC-018）
            for key in ("overview", "positioning", "features", "pricing", "reviews", "social", "swot", "sources"):
                assert content["sections"][key] is not None
            # 失效来源对应产品的 reviews/social 主题被丢弃（不引用无效来源）
            source_ids = {s["id"] for s in content["sections"]["sources"]}
            for item in content["sections"]["reviews"]["items"]:
                for theme in item["pros"] + item["cons"]:
                    assert set(theme["citations"]) <= source_ids
    finally:
        await engine.dispose()


async def test_create_job_idempotency_returns_existing(app, settings: Settings) -> None:
    engine, sm = create_engine_and_sessionmaker(settings)
    try:
        job_id, token1, dup1, anon_id = await _create_job(sm, key="idem-x")
        assert dup1 is False and token1
        async with sm() as session:
            job2, token2, dup2 = await job_service.create_job(
                session,
                session_id=anon_id,
                ip_hash="ip-hash",
                payload=_job_payload(),
                idempotency_key="idem-x",
            )
            assert dup2 is True and token2 is None and job2.id == job_id
            job3, token3, dup3 = await job_service.create_job(
                session,
                session_id=anon_id,
                ip_hash="ip-hash",
                payload=_job_payload(),
                idempotency_key="idem-y",
            )
            assert dup3 is False and job3.id != job_id and token3
    finally:
        await engine.dispose()


# --------------------------------------------------------------------- API 层


def _patch_product_service(app, settings: Settings, responses: list[LLMResponse]) -> None:
    from app.services.products import ProductService
    from app.tools.defaults import build_default_registry

    provider = FakeProvider(responses)
    app.state.product_service = ProductService(
        settings, LLMService(settings, provider), build_default_registry(settings)  # type: ignore[arg-type]
    )


def test_api_resolve_and_discover(client, app, settings: Settings) -> None:
    _patch_product_service(
        app,
        settings,
        [
            LLMResponse(
                content=json.dumps(
                    {
                        "candidates": [
                            {
                                "name": "Notion",
                                "website_url": "https://www.notion.so",
                                "category": "协作工作区",
                                "one_liner": "All-in-one workspace",
                                "confidence": 0.95,
                            }
                        ]
                    }
                )
            ),
            LLMResponse(
                content=json.dumps(
                    {
                        "candidates": [
                            {"name": "Coda", "website_url": "https://coda.io", "reason": "同类产品"}
                        ]
                    }
                )
            ),
            LLMResponse(content=json.dumps({"candidates": []})),
        ],
    )

    resp = client.post("/api/v1/products/resolve", json={"query": "Notion"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["needs_disambiguation"] is False
    assert body["candidates"][0]["name"] == "Notion"

    resp = client.post(
        "/api/v1/competitors/discover",
        json={"product": {"name": "Notion", "website_url": "https://www.notion.so"}},
    )
    assert resp.status_code == 200
    assert resp.json()["candidates"] == [
        {"name": "Coda", "website_url": "https://coda.io", "reason": "同类产品"}
    ]

    resp = client.post("/api/v1/products/resolve", json={"query": "???unknown???"})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "ERR_PRODUCT_NOT_IDENTIFIED"

    resp = client.post("/api/v1/products/resolve", json={"query": ""})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "ERR_VALIDATION_FAILED"


def test_api_job_flow(client, settings: Settings) -> None:
    payload = {"product": ACME, "competitors": [BETA], "options": {"language": "zh"}}

    bad_zero = client.post("/api/v1/jobs", json={**payload, "competitors": []})
    assert bad_zero.status_code == 422
    assert bad_zero.json()["error"]["code"] == "ERR_INSUFFICIENT_COMPETITORS"

    seven = [{"name": f"P{i}", "website_url": f"https://p{i}.example"} for i in range(7)]
    bad_seven = client.post("/api/v1/jobs", json={**payload, "competitors": seven})
    assert bad_seven.status_code == 422
    assert bad_seven.json()["error"]["code"] == "ERR_INVALID_COMPETITOR"

    created = client.post(
        "/api/v1/jobs", json=payload, headers={"Idempotency-Key": "api-idem-1"}
    )
    assert created.status_code == 201
    body = created.json()
    assert body["status"] == "queued" and body["job_token"] and body["duplicate"] is False
    job_token = body["job_token"]

    duplicate = client.post(
        "/api/v1/jobs", json=payload, headers={"Idempotency-Key": "api-idem-1"}
    )
    assert duplicate.status_code in (200, 201)
    dup_body = duplicate.json()
    assert dup_body["duplicate"] is True and dup_body["job_token"] is None

    asyncio.run(_run_claimed_job(settings))

    status_resp = client.get(f"/api/v1/jobs/{job_token}")
    assert status_resp.status_code == 200
    status_body = status_resp.json()
    assert status_body["status"] == "succeeded"
    assert status_body["error"] is None
    assert status_body["progress"]["percent"] == 100.0
    assert len(status_body["progress"]["units"]) == 8  # 2 scopes × 4 source types
    access_token = status_body["report_access_token"]
    manage_token = status_body["manage_token"]
    report_id = status_body["report_id"]
    assert access_token and manage_token and report_id

    sse_resp = client.get(f"/api/v1/jobs/{job_token}/events")
    assert sse_resp.status_code == 200
    assert "text/event-stream" in sse_resp.headers["content-type"]
    sse_text = sse_resp.text
    assert "event: progress" in sse_text
    assert "event: stage" in sse_text
    assert "event: done" in sse_text
    assert "id: 1" in sse_text

    report_resp = client.get(f"/api/v1/reports/{access_token}")
    assert report_resp.status_code == 200
    report_body = report_resp.json()
    assert report_body["schema_version"] == "1.0"
    assert len(report_body["content"]["sections"]["pricing"]["plans"]) == 4
    assert report_body["content"]["sections"]["overview"] is not None
    assert report_body["content"]["sections"]["features"]["matrix"]

    # 本机历史
    history = client.get("/api/v1/me/reports")
    assert history.status_code == 200
    reports = history.json()["reports"]
    assert len(reports) == 1
    assert reports[0]["report_id"] == report_id
    assert reports[0]["access_token"] == access_token

    missing = client.get("/api/v1/reports/not-a-real-token")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "ERR_REPORT_NOT_FOUND"
    assert client.get("/api/v1/jobs/bogus-token").status_code == 404

    async def expire_link() -> None:
        engine, sm = create_engine_and_sessionmaker(settings)
        try:
            from sqlalchemy import update

            async with sm() as session:
                await session.execute(
                    update(ReportLink)
                    .where(ReportLink.token_hash == token_service.hash_token(access_token))
                    .values(expires_at=datetime.now(timezone.utc) - timedelta(minutes=1))
                )
                await session.commit()
        finally:
            await engine.dispose()

    asyncio.run(expire_link())
    expired = client.get(f"/api/v1/reports/{access_token}")
    assert expired.status_code == 410
    assert expired.json()["error"]["code"] == "ERR_SHARE_LINK_EXPIRED"


def test_api_cancel_queued_job(client) -> None:
    payload = {"product": ACME, "competitors": [BETA]}
    created = client.post("/api/v1/jobs", json=payload, headers={"Idempotency-Key": "cancel-1"})
    assert created.status_code == 201
    job_token = created.json()["job_token"]

    cancelled = client.post(f"/api/v1/jobs/{job_token}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

    again = client.post(f"/api/v1/jobs/{job_token}/cancel")
    assert again.status_code == 200 and again.json()["status"] == "cancelled"

    status_body = client.get(f"/api/v1/jobs/{job_token}").json()
    assert status_body["status"] == "cancelled"
    assert status_body["error"]["code"] == "CANCELLED"
    assert status_body["report_access_token"] is None

    sse_text = client.get(f"/api/v1/jobs/{job_token}/events").text
    assert "event: error" in sse_text and "CANCELLED" in sse_text
