"""本机历史、管理凭证、删除与重跑（AC-028 / AC-031 / AC-032）。"""

from __future__ import annotations

import asyncio

from tests.test_pipeline_m1 import ACME, BETA, _run_claimed_job


def _create_and_run_report(client, settings) -> tuple[str, str, str, str]:
    """通过 API 创建任务并跑完流水线，返回 (job_token, report_id, access_token, manage_token)。"""
    payload = {"product": ACME, "competitors": [BETA], "options": {"language": "zh"}}
    created = client.post("/api/v1/jobs", json=payload, headers={"Idempotency-Key": "mgmt-1"})
    assert created.status_code == 201
    job_token = created.json()["job_token"]
    asyncio.run(_run_claimed_job(settings))
    status_body = client.get(f"/api/v1/jobs/{job_token}").json()
    assert status_body["status"] == "succeeded"
    return (
        job_token,
        status_body["report_id"],
        status_body["report_access_token"],
        status_body["manage_token"],
    )


def test_history_and_manage_token_delete(client, settings) -> None:
    job_token, report_id, access_token, manage_token = _create_and_run_report(client, settings)

    # 历史列表可见
    history = client.get("/api/v1/me/reports").json()["reports"]
    assert len(history) == 1
    item = history[0]
    assert item["report_id"] == report_id
    assert item["access_token"] == access_token
    assert item["product_name"] == "Acme"
    assert item["competitor_names"] == ["Beta"]
    assert item["title"] == "Acme 竞品分析报告"

    # 缺少管理 token → 404 ERR_MANAGE_TOKEN_INVALID
    missing = client.delete(f"/api/v1/reports/{access_token}")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "ERR_MANAGE_TOKEN_INVALID"

    wrong = client.delete(
        f"/api/v1/reports/{access_token}", headers={"X-Manage-Token": "wrong-token"}
    )
    assert wrong.status_code == 404
    assert wrong.json()["error"]["code"] == "ERR_MANAGE_TOKEN_INVALID"

    # 报告仍可访问
    assert client.get(f"/api/v1/reports/{access_token}").status_code == 200

    # 正确管理 token → 204 删除
    deleted = client.delete(
        f"/api/v1/reports/{access_token}", headers={"X-Manage-Token": manage_token}
    )
    assert deleted.status_code == 204

    # 删除后访问 → 404，不再出现在历史
    gone = client.get(f"/api/v1/reports/{access_token}")
    assert gone.status_code == 404
    assert gone.json()["error"]["code"] == "ERR_REPORT_NOT_FOUND"
    assert client.get("/api/v1/me/reports").json()["reports"] == []

    # 任务查询不再返回报告 token
    status_body = client.get(f"/api/v1/jobs/{job_token}").json()
    assert status_body["report_access_token"] is None
    assert status_body["manage_token"] is None


def test_rerun_creates_new_job_with_original_config(client, settings) -> None:
    job_token, report_id, access_token, manage_token = _create_and_run_report(client, settings)

    unauthorized = client.post(f"/api/v1/reports/{access_token}/rerun")
    assert unauthorized.status_code == 404
    assert unauthorized.json()["error"]["code"] == "ERR_MANAGE_TOKEN_INVALID"

    rerun = client.post(
        f"/api/v1/reports/{access_token}/rerun",
        headers={"X-Manage-Token": manage_token, "Idempotency-Key": "rerun-1"},
    )
    assert rerun.status_code == 201
    rerun_body = rerun.json()
    assert rerun_body["job_token"] and rerun_body["status"] == "queued"
    assert rerun_body["job_token"] != job_token

    # 旧报告内容与链接保持不变
    original = client.get(f"/api/v1/reports/{access_token}")
    assert original.status_code == 200
    assert original.json()["report_id"] == report_id

    # 历史中仍只有 1 份已生成报告（新任务尚未完成）
    assert len(client.get("/api/v1/me/reports").json()["reports"]) == 1

    # 跑完新任务后历史变为 2 份，旧链接仍可访问
    asyncio.run(_run_claimed_job(settings))
    history = client.get("/api/v1/me/reports").json()["reports"]
    assert len(history) == 2
    assert history[1]["report_id"] == report_id  # 原报告仍在，按时间倒序
    assert client.get(f"/api/v1/reports/{access_token}").status_code == 200


def test_history_isolated_between_anonymous_sessions(client, app, settings) -> None:
    _create_and_run_report(client, settings)
    client.cookies.clear()
    # 新匿名会话（中间件会下发新的 anon_sid）
    history = client.get("/api/v1/me/reports")
    assert history.status_code == 200
    assert history.json()["reports"] == []
