"""限流与配额（AC-029 / AC-030）：会话并发 2 个、单 IP 每日 3 份。"""

from __future__ import annotations

import pytest

from app.config import Settings
from app.errors import AppError, ErrorCode
from tests.test_pipeline_m1 import _create_job, _job_payload
from app.db import create_engine_and_sessionmaker
from app.services import jobs as job_service


async def test_session_concurrency_limit_at_service_layer(app, settings: Settings) -> None:
    limited = settings.model_copy(update={"session_concurrency": 2, "rate_limit_daily_per_ip": 10})
    engine, sm = create_engine_and_sessionmaker(settings)
    try:
        _, _, _, anon_id = await _create_job(sm, key="k1", settings=limited)
        async with sm() as session:
            job2, _, _ = await job_service.create_job(
                session, session_id=anon_id, ip_hash="ip-1", payload=_job_payload(),
                idempotency_key="k2", settings=limited,
            )
            with pytest.raises(AppError) as exc_info:
                await job_service.create_job(
                    session, session_id=anon_id, ip_hash="ip-1", payload=_job_payload(),
                    idempotency_key="k3", settings=limited,
                )
            assert exc_info.value.code == ErrorCode.JOB_LIMIT_REACHED
            assert exc_info.value.status_code == 429
            assert exc_info.value.details == {"limit": 2}

            # 取消一个后释放并发名额
            job_service_cancel = await job_service.cancel_job(session, job2)
            assert job_service_cancel == "cancelled"
            job3, _, _ = await job_service.create_job(
                session, session_id=anon_id, ip_hash="ip-1", payload=_job_payload(),
                idempotency_key="k3", settings=limited,
            )
            assert job3.status == "queued"
    finally:
        await engine.dispose()


async def test_daily_ip_limit_at_service_layer(app, settings: Settings) -> None:
    limited = settings.model_copy(update={"session_concurrency": 10, "rate_limit_daily_per_ip": 2})
    engine, sm = create_engine_and_sessionmaker(settings)
    try:
        await _create_job(sm, key="d1", settings=limited)
        _, _, _, anon2 = await _create_job(sm, key="d2", settings=limited)  # 同一 IP 不同会话
        async with sm() as session:
            with pytest.raises(AppError) as exc_info:
                await job_service.create_job(
                    session,
                    session_id=anon2,
                    ip_hash="ip-hash",  # 与 _create_job 中使用的 ip_hash 一致
                    payload=_job_payload(),
                    idempotency_key="d3",
                    settings=limited,
                )
            assert exc_info.value.code == ErrorCode.DAILY_LIMIT_REACHED
            assert exc_info.value.status_code == 429
            assert exc_info.value.details == {"limit": 2}
    finally:
        await engine.dispose()


def test_api_session_concurrency_and_daily_limits(client) -> None:
    payload = {"product": {"name": "Acme", "website_url": "https://acme.example"}, "competitors": [{"name": "Beta", "website_url": "https://beta.example"}]}

    r1 = client.post("/api/v1/jobs", json=payload, headers={"Idempotency-Key": "c1"})
    r2 = client.post("/api/v1/jobs", json=payload, headers={"Idempotency-Key": "c2"})
    assert r1.status_code == 201 and r2.status_code == 201

    # 第 3 个并发任务 → 429 ERR_JOB_LIMIT_REACHED + Retry-After
    r3 = client.post("/api/v1/jobs", json=payload, headers={"Idempotency-Key": "c3"})
    assert r3.status_code == 429
    assert r3.json()["error"]["code"] == "ERR_JOB_LIMIT_REACHED"
    assert "retry-after" in r3.headers

    # 取消已有任务释放并发，但每日配额不返还（默认 3/天）
    for job_token in (r1.json()["job_token"], r2.json()["job_token"]):
        assert client.post(f"/api/v1/jobs/{job_token}/cancel").json()["status"] == "cancelled"
    r3 = client.post("/api/v1/jobs", json=payload, headers={"Idempotency-Key": "c3"})
    assert r3.status_code == 201  # 当天第 3 份
    assert client.post(f"/api/v1/jobs/{r3.json()['job_token']}/cancel").status_code == 200

    # 第 4 份 → 429 ERR_DAILY_LIMIT_REACHED
    r4 = client.post("/api/v1/jobs", json=payload, headers={"Idempotency-Key": "c4"})
    assert r4.status_code == 429
    assert r4.json()["error"]["code"] == "ERR_DAILY_LIMIT_REACHED"
    assert r4.json()["error"]["details"] == {"limit": 3}
