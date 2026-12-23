"""M4 硬化测试：成本护栏与降级、成本事件/指标/告警、AC-006 竞品校验、离线评测集。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from app.adapters.base import ScopeTarget
from app.adapters.official import OfficialAdapter
from app.config import Settings
from app.db import create_engine_and_sessionmaker
from app.llm.client import LLMService
from app.llm.providers.deepseek import LLMResponse
from app.models import AnalysisJob, CostEvent, SourceDocument
from app.pipeline.collect import build_scopes, collect_stage
from app.services.alerts import evaluate_alerts
from app.services.cost import estimate_llm_cost, record_job_cost
from app.tools.context import BudgetState, ToolContext
from app.tools.cost_policy import is_degraded, should_skip_noncore
from app.tools.fetch_page import FetchPageInput, FetchedPage
from app.tools.registry import ToolDef, ToolRegistry, ToolResult

from tests.fakes import FakeFetchTool, fake_registry
from tests.test_llm_service import FakeProvider
from tests.test_m3 import ACME, BETA, _create_and_run

import pytest


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str


class _CostlyFetchTool(ToolDef[FetchPageInput, FetchedPage]):
    def __init__(self) -> None:
        super().__init__(
            name="fetch_page",
            description="costly fetch",
            input_model=FetchPageInput,
            output_model=FetchedPage,
            timeout_s=5,
            max_retries=0,
            cost_hint_usd=0.05,
        )

    async def run(self, ctx: ToolContext, params: FetchPageInput) -> ToolResult[FetchedPage]:
        page = FetchedPage(
            url=params.url,
            final_url=params.url,
            status=200,
            title="Home",
            markdown="# Welcome\n\nProduct homepage with enough content to be valid.",
            fetched_at=datetime.now(timezone.utc),
        )
        return ToolResult.success(page, cost_usd=0.05)


def test_cost_policy_thresholds() -> None:
    budget = BudgetState(limit_usd=2.0)
    assert is_degraded(budget) is False
    budget.add(1.4)  # 70%
    assert is_degraded(budget) is True
    assert should_skip_noncore(budget, "social") is False
    budget.add(0.4)  # 90%
    assert should_skip_noncore(budget, "social") is True
    assert should_skip_noncore(budget, "reviews") is True
    assert should_skip_noncore(budget, "official") is False
    assert should_skip_noncore(budget, "pricing") is False
    # limit=0 表示不启用护栏
    unlimited = BudgetState(limit_usd=0.0, spent_usd=100.0)
    assert is_degraded(unlimited) is False
    assert should_skip_noncore(unlimited, "social") is False


async def test_llm_cost_estimated_and_added_to_budget(settings: Settings) -> None:
    assert estimate_llm_cost(settings, 1_000_000, 1_000_000) == round(
        settings.llm_price_input_per_m_usd + settings.llm_price_output_per_m_usd, 6
    )
    provider = FakeProvider(
        [LLMResponse(content='{"value": "ok"}', input_tokens=1_000_000, output_tokens=1_000_000)]
    )
    llm = LLMService(settings, provider)  # type: ignore[arg-type]
    budget = BudgetState(limit_usd=10.0)
    result = await llm.structured(_Answer, "sys", "content", purpose="cost_test", budget=budget)
    assert result.value == "ok"
    assert budget.spent_usd == round(
        settings.llm_price_input_per_m_usd + settings.llm_price_output_per_m_usd, 6
    )


async def test_adapter_accounts_tool_cost_in_budget() -> None:
    registry = ToolRegistry()
    registry.register(_CostlyFetchTool())
    adapter = OfficialAdapter(registry)
    ctx = ToolContext(budget=BudgetState(limit_usd=1.0))
    drafts = await adapter.collect(ctx, ScopeTarget(key="main", name="Acme", website_url="https://acme.example"))
    assert drafts[0].status == "ok"
    assert ctx.budget.spent_usd == 0.05


async def test_cost_guardrail_skips_noncore_units_with_coverage_marker(app, settings: Settings) -> None:
    from tests.test_pipeline_m1 import _create_job

    engine, sm = create_engine_and_sessionmaker(settings)
    try:
        job_id, _, _, _ = await _create_job(sm, key="budget-skip")
        scopes = build_scopes({"name": "Acme", "website_url": "https://acme.example"}, [BETA])
        ctx = ToolContext(
            job_id=job_id,
            budget=BudgetState(limit_usd=1.0, spent_usd=0.95),  # 95% → 跳过非核心单元
        )
        await collect_stage(
            sessionmaker=sm,
            job_id=job_id,
            scopes=scopes,
            registry=fake_registry(),
            ctx=ctx,
        )

        async with sm() as session:
            docs = list(
                await session.scalars(
                    select(SourceDocument).where(SourceDocument.job_id == job_id)
                )
            )
        by_type: dict[str, set[str]] = {}
        for doc in docs:
            by_type.setdefault(doc.source_type, set()).add(doc.status)
        assert by_type["official"] == {"ok"}
        assert by_type["pricing"] == {"ok"}
        assert by_type["reviews"] == {"unavailable"}
        assert by_type["social"] == {"unavailable"}
        skipped = [d for d in docs if d.source_type in ("reviews", "social")]
        assert skipped and all(d.error_code == "cost_budget" for d in skipped)
    finally:
        await engine.dispose()


def test_metrics_endpoint_and_cost_events(client, settings: Settings) -> None:
    _create_and_run(client, settings, key="metrics-1")
    resp = client.get("/metrics")
    assert resp.status_code == 200
    data = resp.json()
    assert data["jobs"]["total"] >= 1
    assert data["jobs"]["by_status"].get("succeeded") == 1
    assert data["jobs"]["duration_s"]["p95"] >= 0
    assert "pricing" in data["sources"]["by_source_type_status"]
    assert data["sources"]["success_rate"]["official"] == 1.0
    assert data["costs"]["events"] >= 1
    assert data["costs"]["total_usd"] > 0
    assert data["costs"]["max_job_usd"] <= settings.max_job_cost_usd
    assert isinstance(data["alerts"], list)


async def test_record_job_cost_and_alert_rules(app, settings: Settings) -> None:
    alert_settings = settings.model_copy(
        update={
            "alert_min_samples": 1,
            "alert_source_success_rate_min": 0.9,
            "alert_failure_rate_max": 0.1,
            "alert_queue_depth_max": 0,
        }
    )
    engine, sm = create_engine_and_sessionmaker(settings)
    try:
        from tests.test_pipeline_m1 import _create_job

        # 队列积压：一个 queued 任务
        await _create_job(sm, key="alert-queued")
        # 失败任务 + 不可用来源 + 超限成本
        failed_id, _, _, anon_id = await _create_job(sm, key="alert-failed")
        async with sm() as session:
            job = await session.get(AnalysisJob, failed_id)
            assert job is not None
            job.status = "failed"
            job.started_at = datetime.now(timezone.utc)
            job.finished_at = datetime.now(timezone.utc)
            session.add(
                SourceDocument(
                    job_id=failed_id,
                    scope_key="main",
                    source_type="social",
                    platform="reddit",
                    url="https://reddit.com/x",
                    status="unavailable",
                    error_code="SOURCE_UNAVAILABLE",
                )
            )
            await session.commit()
        await record_job_cost(sm, job_id=failed_id, cost_usd=3.5)
        async with sm() as session:
            events = list(await session.scalars(select(CostEvent)))
            assert len(events) == 1 and events[0].cost_usd == 3.5

        alerts = await evaluate_alerts(sm, alert_settings)
        rules = {alert["rule"] for alert in alerts}
        assert "queue_backlog" in rules
        assert "job_failure_rate_high" in rules
        assert "source_success_rate_low" in rules
        assert "job_cost_over_limit" in rules
    finally:
        await engine.dispose()


async def test_alerts_ignore_structural_unavailability(app, settings: Settings) -> None:
    alert_settings = settings.model_copy(update={"alert_min_samples": 1})
    engine, sm = create_engine_and_sessionmaker(settings)
    try:
        from tests.test_pipeline_m1 import _create_job

        job_id, _, _, _ = await _create_job(sm, key="alert-noise")
        async with sm() as session:
            session.add(
                SourceDocument(
                    job_id=job_id, scope_key="main", source_type="social", platform="reddit",
                    url="", status="no_data",
                )
            )
            session.add(
                SourceDocument(
                    job_id=job_id, scope_key="main", source_type="social", platform="x",
                    url="", status="unavailable", error_code="NO_TOKEN",
                )
            )
            await session.commit()
        alerts = await evaluate_alerts(sm, alert_settings)
        assert "source_success_rate_low" not in {alert["rule"] for alert in alerts}
    finally:
        await engine.dispose()


def test_validate_competitor_endpoint(client, app) -> None:
    app.state.registry = fake_registry()
    ok = client.post("/api/v1/competitors/validate", json={"url": "https://coda.io"})
    assert ok.status_code == 200
    assert ok.json()["title"] == "Home"

    bad_scheme = client.post("/api/v1/competitors/validate", json={"url": "ftp://coda.io"})
    assert bad_scheme.status_code == 422
    assert bad_scheme.json()["error"]["code"] == "ERR_INVALID_COMPETITOR"

    app.state.registry = fake_registry(fetch_tool=FakeFetchTool(fail_for="bad.example"))
    unreachable = client.post(
        "/api/v1/competitors/validate", json={"url": "https://bad.example"}
    )
    assert unreachable.status_code == 422
    body = unreachable.json()["error"]
    assert body["code"] == "ERR_INVALID_COMPETITOR"
    assert body["details"]["reason"] == "SOURCE_UNAVAILABLE"


def test_cors_only_enabled_when_configured(tmp_path) -> None:
    import asyncio

    from fastapi.testclient import TestClient

    from app.db import Base, create_engine_and_sessionmaker
    from app.main import create_app

    def _make(client_origin: str):
        settings = Settings(
            _env_file=None,  # type: ignore[call-arg]
            app_env="ci",
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'cors.db').as_posix()}",
            ip_hash_salt="unit-test-salt",
            cookie_secure=False,
            cors_allow_origins=client_origin,
        )

        async def _create() -> None:
            engine, _ = create_engine_and_sessionmaker(settings)
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            await engine.dispose()

        asyncio.run(_create())
        return create_app(settings, start_worker=False)

    headers = {
        "Origin": "http://localhost:3000",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type,idempotency-key",
    }
    with TestClient(_make("http://localhost:3000")) as c:
        preflight = c.options("/api/v1/jobs", headers=headers)
        assert preflight.status_code == 200
        assert preflight.headers["access-control-allow-origin"] == "http://localhost:3000"
        assert preflight.headers.get("access-control-allow-credentials") == "true"

    with TestClient(_make("")) as c:
        plain = c.options("/api/v1/jobs", headers=headers)
        assert "access-control-allow-origin" not in plain.headers


def test_offline_eval_and_injection_corpus_pass() -> None:
    from eval.runner import run_offline_eval

    result = run_offline_eval()
    assert result["cases"] == 20
    assert result["pricing_accuracy"] >= 0.95
    assert result["feature_accuracy"] >= 0.95
    assert result["citation_coverage"] == 1.0
    assert result["injection_total"] >= 8
    assert result["injection_pass_rate"] == 1.0
    assert result["passed"] is True
