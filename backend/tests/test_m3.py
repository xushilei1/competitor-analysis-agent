"""M3 P1 功能测试（AC-034 ~ AC-039）：导出、链接管理、自定义维度/禁用维度、强制刷新、语言切换、补充来源。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.config import Settings
from app.db import create_engine_and_sessionmaker
from app.llm.client import LLMService
from app.llm.providers.deepseek import LLMResponse
from app.models import AnalysisJob, ExtractionRecord, ReportLink, SourceDocument
from app.pipeline.orchestrator import JobOrchestrator
from app.worker import claim_next_job

from tests.fakes import ScriptedProvider, fake_registry
from tests.test_llm_service import FakeProvider

ACME = {"name": "Acme", "website_url": "https://acme.example"}
BETA = {"name": "Beta", "website_url": "https://beta.example"}


async def _run_pending(settings: Settings, provider: ScriptedProvider | None = None) -> str | None:
    engine, sm = create_engine_and_sessionmaker(settings)
    try:
        orchestrator = JobOrchestrator(
            settings, sm, fake_registry(), LLMService(settings, provider or ScriptedProvider())  # type: ignore[arg-type]
        )
        claimed = await claim_next_job(sm)
        if claimed is not None:
            await orchestrator.run_job(claimed)
        return claimed
    finally:
        await engine.dispose()


def _create_and_run(
    client,
    settings: Settings,
    *,
    options: dict | None = None,
    provider: ScriptedProvider | None = None,
    key: str = "m3-1",
):
    payload = {"product": ACME, "competitors": [BETA], "options": options or {"language": "zh"}}
    created = client.post("/api/v1/jobs", json=payload, headers={"Idempotency-Key": key})
    assert created.status_code == 201, created.text
    job_token = created.json()["job_token"]
    asyncio.run(_run_pending(settings, provider))
    status_body = client.get(f"/api/v1/jobs/{job_token}").json()
    return job_token, status_body


def test_export_markdown_json_pdf(client, settings: Settings) -> None:
    _, status_body = _create_and_run(client, settings)
    assert status_body["status"] == "succeeded"
    access = status_body["report_access_token"]

    # Markdown
    md = client.get(f"/api/v1/reports/{access}/export", params={"format": "md"})
    assert md.status_code == 200
    assert md.headers["content-type"].startswith("text/markdown")
    assert "attachment" in md.headers["content-disposition"]
    text = md.text
    assert "# Acme 竞品分析报告" in text
    assert "## 3. 定价与计费方式" in text
    assert "## 数据覆盖与来源清单" in text
    assert "https://acme.example/pricing" in text  # 来源 URL
    assert "抓取时间" in text  # 抓取时间
    assert "Starter" in text and "10.00" in text

    # JSON
    js = client.get(f"/api/v1/reports/{access}/export", params={"format": "json"})
    assert js.status_code == 200
    assert js.headers["content-type"].startswith("application/json")
    data = js.json()
    assert data["schema_version"] == "1.0"
    assert data["subject"]["name"] == "Acme"
    assert data["sections"]["sources"] and data["sections"]["sources"][0]["url"]
    assert data["sections"]["coverage"][0]["fetched_at"]

    # PDF
    pdf = client.get(f"/api/v1/reports/{access}/export", params={"format": "pdf"})
    assert pdf.status_code == 200
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.headers["content-disposition"].endswith('.pdf"')
    assert pdf.content.startswith(b"%PDF")
    assert len(pdf.content) > 1200

    # 非法 format
    bad = client.get(f"/api/v1/reports/{access}/export", params={"format": "html"})
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "ERR_VALIDATION_FAILED"

    # 失效 token
    assert client.get("/api/v1/reports/nope/export").status_code == 404


def test_link_management_expire_regenerate_revoke(client, settings: Settings) -> None:
    _, status_body = _create_and_run(client, settings)
    access = status_body["report_access_token"]
    manage = status_body["manage_token"]
    assert access and manage

    # 无有效管理 token → 404
    no_manage = client.patch(f"/api/v1/reports/{access}", json={"regenerate_access_link": True})
    assert no_manage.status_code == 404
    assert no_manage.json()["error"]["code"] == "ERR_MANAGE_TOKEN_INVALID"

    # 过期时间必须在未来
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    bad_expiry = client.patch(
        f"/api/v1/reports/{access}",
        json={"expires_at": past},
        headers={"X-Manage-Token": manage},
    )
    assert bad_expiry.status_code == 422

    # 设置 7 天有效期
    expiry = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
    updated = client.patch(
        f"/api/v1/reports/{access}",
        json={"expires_at": expiry},
        headers={"X-Manage-Token": manage},
    )
    assert updated.status_code == 200
    body = updated.json()
    assert body["access_token"] == access
    assert body["expires_at"] is not None and body["revoked"] is False
    assert client.get(f"/api/v1/reports/{access}").status_code == 200

    # 重新生成访问链接：新链接可用，旧链接立即 410
    regenerated = client.patch(
        f"/api/v1/reports/{access}",
        json={"regenerate_access_link": True},
        headers={"X-Manage-Token": manage},
    )
    assert regenerated.status_code == 200
    new_token = regenerated.json()["access_token"]
    assert new_token and new_token != access
    old_resp = client.get(f"/api/v1/reports/{access}")
    assert old_resp.status_code == 410
    assert old_resp.json()["error"]["code"] == "ERR_SHARE_LINK_EXPIRED"
    assert client.get(f"/api/v1/reports/{new_token}").status_code == 200

    # 撤销链接
    revoked = client.patch(
        f"/api/v1/reports/{new_token}",
        json={"revoke": True},
        headers={"X-Manage-Token": manage},
    )
    assert revoked.status_code == 200
    assert revoked.json()["revoked"] is True
    assert revoked.json()["access_token"] is None
    rev_resp = client.get(f"/api/v1/reports/{new_token}")
    assert rev_resp.status_code == 410

    # 已撤销链接仍可用管理 token 重新生成（历史条目仍保留）
    again = client.patch(
        f"/api/v1/reports/{new_token}",
        json={"regenerate_access_link": True},
        headers={"X-Manage-Token": manage},
    )
    assert again.status_code == 200
    final_token = again.json()["access_token"]
    assert final_token and final_token != new_token
    assert client.get(f"/api/v1/reports/{final_token}").status_code == 200

    history = client.get("/api/v1/me/reports").json()["reports"]
    assert history[0]["access_token"] == final_token
    assert history[0]["link_active"] is True

    # 链接过期 → 410
    async def expire() -> None:
        engine, sm = create_engine_and_sessionmaker(settings)
        try:
            from sqlalchemy import update

            async with sm() as session:
                await session.execute(
                    update(ReportLink)
                    .where(ReportLink.token_hash.is_not(None), ReportLink.kind == "access")
                    .values(expires_at=datetime.now(timezone.utc) - timedelta(minutes=1))
                    .execution_options(synchronize_session=False)
                )
                await session.commit()
        finally:
            await engine.dispose()

    asyncio.run(expire())
    expired = client.get(f"/api/v1/reports/{final_token}")
    assert expired.status_code == 410


class _InsufficientCustomProvider(ScriptedProvider):
    async def chat(self, messages, **kwargs):  # noqa: ANN001, ANN003
        system = next((m.get("content") or "" for m in messages if m["role"] == "system"), "")
        if "自定义分析维度抽取器" in system:
            self.calls.append("custom_dimension")
            return LLMResponse(
                content='{"data_sufficient": true, "findings": [{"statement": "无来源结论", "source_ids": ["S99"]}], "note": ""}'
            )
        return await super().chat(messages, **kwargs)


def test_custom_and_disabled_dimensions(client, settings: Settings) -> None:
    options = {
        "language": "zh",
        "disabled_dimensions": ["social", "swot"],
        "custom_dimensions": [
            {
                "name": "是否提供公开 API 及文档链接",
                "description": "产品是否提供公开 API，以及开发者文档入口",
                "fields": ["API 文档链接"],
            }
        ],
    }
    _, status_body = _create_and_run(client, settings, options=options)
    assert status_body["status"] == "succeeded"
    # 被禁用的 social 采集单元不出现
    units = status_body["progress"]["units"]
    assert all(u["source_type"] != "social" for u in units)
    access = status_body["report_access_token"]

    report = client.get(f"/api/v1/reports/{access}").json()["content"]
    sections = report["sections"]
    assert sections["social"] is None
    assert sections["swot"] is None
    assert sections["reviews"] is not None
    assert sections["overview"] is not None

    custom = sections["custom_dimensions"]
    assert len(custom) == 1
    item = custom[0]
    assert item["name"] == "是否提供公开 API 及文档链接"
    assert item["data_sufficient"] is True
    assert len(item["findings"]) == 1
    source_ids = {s["id"] for s in sections["sources"]}
    assert set(item["findings"][0]["citations"]) <= source_ids  # S99 被丢弃
    assert item["findings"][0]["citations"]
    assert item["findings"][0]["claim_type"] == "fact"
    assert item["findings"][0]["confidence"] in ("high", "medium", "low")

    # 数据不足路径：模型声称充分但引用均无效 → verifier 标记 data_sufficient=false
    _, status2 = _create_and_run(
        client,
        settings,
        options={
            "language": "zh",
            "custom_dimensions": [
                {"name": "是否有移动 App", "description": "是否提供原生移动应用", "fields": []}
            ],
        },
        provider=_InsufficientCustomProvider(),
        key="m3-insufficient",
    )
    assert status2["status"] == "succeeded"
    report2 = client.get(f"/api/v1/reports/{status2['report_access_token']}").json()["content"]
    custom2 = report2["sections"]["custom_dimensions"][0]
    assert custom2["data_sufficient"] is False
    assert custom2["findings"] == []
    assert "数据不足" in (custom2["note"] or "")


def test_job_options_validation_limits(client) -> None:
    base = {"product": ACME, "competitors": [BETA]}

    four_dims = [
        {"name": f"维度{i}", "description": "描述", "fields": []} for i in range(4)
    ]
    resp = client.post("/api/v1/jobs", json={**base, "options": {"custom_dimensions": four_dims}})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "ERR_VALIDATION_FAILED"

    eleven_urls = [{"scope_key": "main", "url": f"https://e{i}.example/"} for i in range(11)]
    resp = client.post("/api/v1/jobs", json={**base, "options": {"extra_urls": eleven_urls}})
    assert resp.status_code == 422

    bad_scheme = client.post(
        "/api/v1/jobs",
        json={**base, "options": {"extra_urls": [{"scope_key": "main", "url": "ftp://x.example"}]}},
    )
    assert bad_scheme.status_code == 422

    bad_scope = client.post(
        "/api/v1/jobs",
        json={**base, "options": {"extra_urls": [{"scope_key": "c9", "url": "https://x.example"}]}},
    )
    assert bad_scope.status_code == 422
    assert bad_scope.json()["error"]["code"] == "ERR_VALIDATION_FAILED"


def test_extra_urls_collected_and_cited(client, settings: Settings) -> None:
    options = {
        "language": "zh",
        "extra_urls": [
            {"scope_key": "main", "url": "https://extra.example/blog/api-announcement"},
            {"scope_key": "c1", "url": "https://beta-extra.example/docs/roadmap"},
        ],
    }
    _, status_body = _create_and_run(client, settings, options=options)
    assert status_body["status"] == "succeeded"
    access = status_body["report_access_token"]

    report = client.get(f"/api/v1/reports/{access}").json()["content"]
    sections = report["sections"]
    source_urls = {s["url"] for s in sections["sources"]}
    assert "https://extra.example/blog/api-announcement" in source_urls
    assert "https://beta-extra.example/docs/roadmap" in source_urls
    manual_coverage = [c for c in sections["coverage"] if c["platform"] == "manual"]
    assert len(manual_coverage) == 2
    assert {c["scope_key"] for c in manual_coverage} == {"main", "c1"}
    assert all(c["status"] == "ok" for c in manual_coverage)

    async def manual_docs() -> list[SourceDocument]:
        engine, sm = create_engine_and_sessionmaker(settings)
        try:
            async with sm() as session:
                return list(
                    await session.scalars(
                        select(SourceDocument).where(SourceDocument.platform == "manual")
                    )
                )
        finally:
            await engine.dispose()

    docs = asyncio.run(manual_docs())
    assert len(docs) == 2


def test_force_refresh_reuses_cache_within_ttl(client, settings: Settings) -> None:
    async def doc_fetched_times() -> dict:
        engine, sm = create_engine_and_sessionmaker(settings)
        try:
            async with sm() as session:
                rows = list(
                    await session.scalars(
                        select(SourceDocument).where(
                            SourceDocument.source_type.in_(("official", "pricing")),
                            SourceDocument.platform != "manual",
                        )
                    )
                )
                # 按 job 分组返回最新一次任务的时间戳
                jobs = list(await session.scalars(select(AnalysisJob).order_by(AnalysisJob.created_at)))
                latest_job = jobs[-1]
                return {
                    (r.scope_key, r.source_type, r.url): r.fetched_at
                    for r in rows
                    if r.job_id == latest_job.id
                }
        finally:
            await engine.dispose()

    _, s1 = _create_and_run(client, settings, options={"language": "zh"}, key="ff-1")
    assert s1["status"] == "succeeded"
    first = asyncio.run(doc_fetched_times())

    _, s2 = _create_and_run(client, settings, options={"language": "zh"}, key="ff-2")
    assert s2["status"] == "succeeded"
    second = asyncio.run(doc_fetched_times())
    # 72h 内未选择强制刷新 → 复用缓存，保留原始抓取时间
    assert second == first

    _, s3 = _create_and_run(
        client, settings, options={"language": "zh", "force_refresh": True}, key="ff-3"
    )
    assert s3["status"] == "succeeded"
    third = asyncio.run(doc_fetched_times())
    # 强制刷新 → 重新采集，抓取时间更新
    assert third != first
    for key, value in third.items():
        assert value > first[key]


def test_language_switch_keeps_sources_and_does_not_recollect(client, app, settings: Settings) -> None:
    _, status_body = _create_and_run(client, settings)
    access = status_body["report_access_token"]
    manage = status_body["manage_token"]

    before = client.get(f"/api/v1/reports/{access}").json()["content"]
    assert before["language"] == "zh"
    before_sources = before["sections"]["sources"]
    before_overview = before["sections"]["overview"]["summary"]

    provider = ScriptedProvider()
    app.state.llm = LLMService(settings, provider)  # type: ignore[arg-type]

    # 只读访问者（无管理凭证）：返回英文版本但不持久化
    resp = client.post(f"/api/v1/reports/{access}/language", json={"language": "en"})
    assert resp.status_code == 200
    en = resp.json()["content"]
    assert en["language"] == "en"
    assert en["sections"]["overview"]["summary"]["statement"].startswith("EN: ")
    assert en["sections"]["overview"]["summary"]["citations"] == before_overview["citations"]
    assert en["sections"]["features"]["matrix"][0]["feature"].startswith("EN: ")
    assert en["sections"]["sources"] == before_sources  # URL 与抓取时间不变
    assert en["sections"]["coverage"] == before["sections"]["coverage"]
    assert provider.calls == ["localize_report"]  # 仅本地化调用，未触发采集
    assert client.get(f"/api/v1/reports/{access}").json()["content"]["language"] == "zh"

    # 管理凭证持有者：翻译结果写回报告
    resp2 = client.post(
        f"/api/v1/reports/{access}/language",
        json={"language": "en"},
        headers={"X-Manage-Token": manage},
    )
    assert resp2.status_code == 200
    persisted = client.get(f"/api/v1/reports/{access}").json()["content"]
    assert persisted["language"] == "en"
    assert persisted["sections"]["overview"]["summary"]["statement"].startswith("EN: ")
    assert persisted["sections"]["sources"] == before_sources
    assert persisted["sections"]["coverage"] == before["sections"]["coverage"]
    assert provider.calls.count("localize_report") == 2

    # 来源文档数量未变化（未重新采集）
    async def count_docs() -> int:
        engine, sm = create_engine_and_sessionmaker(settings)
        try:
            async with sm() as session:
                return len(list(await session.scalars(select(SourceDocument))))
        finally:
            await engine.dispose()

    assert asyncio.run(count_docs()) == 10  # 2 scopes × (official+pricing+g2+reddit+x)
