"""E2E 用 Mock 后端：按设计 §9 的 API 契约返回确定性数据，不调用任何外部服务。

用于前端 Playwright（Microsoft Edge）端到端测试：
- 产品识别 / 竞品发现 / 竞品校验
- 任务创建、进度（时间驱动：queued → running → succeeded）、SSE、取消
- 报告查看、语言切换、链接管理（PATCH/DELETE/重跑）、本机历史、导出

也可独立运行：`python -m e2e.mock_backend --port 9099`
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import FastAPI, Header, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI(title="Competitor Agent E2E Mock Backend")

ISO_NOW = "2026-12-23T12:00:00+00:00"


def _empty_state() -> dict[str, Any]:
    return {
        "jobs": {},
        "reports": {},
        "history": [],
        "counters": {"job": 0, "report": 0},
    }


STATE: dict[str, Any] = _empty_state()


def _error(code: str, message: str, status: int, details: dict | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message, "details": details or {}, "request_id": "mock"}},
    )


def _content(language: str, report_id: str) -> dict[str, Any]:
    en = language == "en"

    def t(zh: str, en_text: str) -> str:
        return en_text if en else zh

    return {
        "schema_version": "1.0",
        "report_id": report_id,
        "generated_at": ISO_NOW,
        "language": language,
        "subject": {
            "key": "main",
            "name": "Notion",
            "website_url": "https://www.notion.com",
            "category": t("协作工作空间", "Collaboration workspace"),
            "one_liner": t("一体化协作工作空间", "All-in-one workspace"),
        },
        "competitors": [{"key": "c1", "name": "Coda", "website_url": "https://coda.io"}],
        "sections": {
            "overview": {
                "summary": {
                    "statement": t("主产品与竞品各有侧重。", "The main product differs from the competitor."),
                    "claim_type": "fact",
                    "confidence": "high",
                    "citations": ["S01", "S02"],
                }
            },
            "positioning": {
                "items": [
                    {
                        "scope_key": "main",
                        "target_users": [t("产品团队", "Product teams")],
                        "statement": t("面向协作团队。", "Built for collaboration teams."),
                        "claim_type": "fact",
                        "confidence": "medium",
                        "citations": ["S01"],
                    }
                ]
            },
            "features": {
                "categories": ["Real-time Collaboration", "Platform, Mobile & Offline"],
                "matrix": [
                    {
                        "feature": t("实时协作", "Real-time collaboration"),
                        "category": "Real-time Collaboration",
                        "values": {"main": "supported", "c1": "partial"},
                        "evidence": {"main": ["S01"], "c1": ["S02"]},
                    },
                    {
                        "feature": t("离线模式", "Offline mode"),
                        "category": "Platform, Mobile & Offline",
                        "values": {"main": "unknown", "c1": "unknown"},
                        "evidence": {"main": [], "c1": []},
                    },
                ],
            },
            "pricing": {
                "plans": [
                    {
                        "scope_key": "main",
                        "plan_name": "Starter",
                        "price": 10.0,
                        "currency": "USD",
                        "billing_period": "month",
                        "unit": "seat",
                        "normalized_monthly_per_seat": 10.0,
                        "limits": "10 users",
                        "trial": True,
                        "source_ids": ["S01"],
                    },
                    {
                        "scope_key": "c1",
                        "plan_name": "Team",
                        "price": 120.0,
                        "currency": "USD",
                        "billing_period": "year",
                        "unit": "seat",
                        "normalized_monthly_per_seat": 10.0,
                        "limits": None,
                        "trial": None,
                        "source_ids": ["S02"],
                    },
                ],
                "notes": [],
            },
            "reviews": {
                "items": [
                    {
                        "scope_key": "main",
                        "platform": "g2",
                        "rating": 4.5,
                        "review_count": 1200,
                        "source_ids": ["S03"],
                        "pros": [{"theme": t("易用", "Easy to use"), "excerpt": "easy to use", "citations": ["S03"]}],
                        "cons": [{"theme": t("价格高", "Pricey"), "excerpt": "pricing is high", "citations": ["S03"]}],
                    }
                ]
            },
            "social": {
                "items": [
                    {
                        "scope_key": "main",
                        "platform": "reddit",
                        "mention_level": "medium",
                        "sentiment": "mixed",
                        "source_ids": [],
                        "topics": [],
                    }
                ]
            },
            "swot": {
                "items": [
                    {
                        "scope_key": "main",
                        "strengths": [
                            {
                                "statement": t("优势一", "Strength one"),
                                "claim_type": "fact",
                                "confidence": "high",
                                "citations": ["S01"],
                            }
                        ],
                        "weaknesses": [
                            {
                                "statement": t("劣势一", "Weakness one"),
                                "claim_type": "fact",
                                "confidence": "low",
                                "citations": ["S03"],
                            }
                        ],
                        "note": t("证据不足：不足 3 条", "Insufficient evidence: fewer than 3"),
                    }
                ]
            },
            "opportunities": [
                {
                    "title": t("机会一", "Opportunity one"),
                    "statement": t("差异化建议。", "Differentiation advice."),
                    "claim_type": "inference",
                    "confidence": "low",
                    "citations": ["S02"],
                    "basis": t("依据", "Basis"),
                }
            ],
            "custom_dimensions": [
                {
                    "name": t("是否提供 API", "Public API"),
                    "description": t("是否提供公开 API", "Whether a public API is offered"),
                    "data_sufficient": True,
                    "findings": [
                        {
                            "statement": t("提供公开 API。", "A public API is available."),
                            "claim_type": "fact",
                            "confidence": "medium",
                            "citations": ["S01"],
                        }
                    ],
                    "note": None,
                }
            ],
            "coverage": [
                {"scope_key": "main", "source_type": "official", "platform": "official", "status": "ok", "url": "https://www.notion.com", "fetched_at": ISO_NOW},
                {"scope_key": "main", "source_type": "pricing", "platform": "official", "status": "ok", "url": "https://www.notion.com/pricing", "fetched_at": ISO_NOW},
                {"scope_key": "c1", "source_type": "social", "platform": "x", "status": "unavailable", "url": None, "fetched_at": ISO_NOW},
            ],
            "sources": [
                {"id": "S01", "source_type": "pricing", "platform": "official", "url": "https://www.notion.com/pricing", "title": "Notion Pricing", "fetched_at": ISO_NOW, "snippet": "Starter $10"},
                {"id": "S02", "source_type": "pricing", "platform": "official", "url": "https://coda.io/pricing", "title": "Coda Pricing", "fetched_at": ISO_NOW, "snippet": "Team $120"},
                {"id": "S03", "source_type": "reviews", "platform": "g2", "url": "https://www.g2.com/products/notion/reviews", "title": "Notion Reviews | G2", "fetched_at": ISO_NOW, "snippet": "easy to use"},
            ],
        },
    }


def _create_job(payload: dict[str, Any]) -> dict[str, Any]:
    STATE["counters"]["job"] += 1
    token = f"job-{STATE['counters']['job']}"
    job = {
        "token": token,
        "created": time.monotonic(),
        "status": "queued",
        "stage": "queued",
        "cancelled": False,
        "report_access_token": None,
        "manage_token": None,
        "report_id": None,
        "prod_created": False,
        "product": payload.get("product", {}),
        "competitors": payload.get("competitors", []),
        "options": payload.get("options", {}),
        "units_done": 0,
        "total_units": 8,
        "percent": 0.0,
    }
    STATE["jobs"][token] = job
    return job


def _advance_job(job: dict[str, Any]) -> None:
    if job["cancelled"] or job["report_access_token"]:
        return
    elapsed = time.monotonic() - job["created"]
    if elapsed < 0.25:
        job["status"], job["stage"], job["units_done"], job["percent"] = "queued", "queued", 0, 0.0
    elif elapsed < 1.0:
        job["status"], job["stage"], job["units_done"], job["percent"] = "running", "collect", 3, 37.5
    else:
        STATE["counters"]["report"] += 1
        n = STATE["counters"]["report"]
        report_id = f"rpt-{n}"
        access = f"access-{n}"
        manage = f"manage-{n}"
        report = {
            "report_id": report_id,
            "access": access,
            "manage": manage,
            "content": _content("zh", report_id),
            "deleted": False,
            "revoked": False,
            "expires_at": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
            "subject_name": str(job["product"].get("name") or "Notion"),
            "competitor_names": [c.get("name", "") for c in job["competitors"]],
            "created_at": datetime.now(timezone.utc).isoformat(),
            "job": job,
        }
        STATE["reports"][access] = report
        STATE["history"].insert(0, report)
        job.update(
            {
                "status": "succeeded",
                "stage": "persist",
                "units_done": 8,
                "percent": 100.0,
                "report_access_token": access,
                "manage_token": manage,
                "report_id": report_id,
            }
        )


def _find_report(access_token: str) -> dict[str, Any] | None:
    return STATE["reports"].get(access_token)


# --------------------------------------------------------------------- routes


@app.post("/__reset")
async def reset_state() -> dict[str, str]:
    STATE.clear()
    STATE.update(_empty_state())
    return {"status": "reset"}


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/v1/products/resolve")
async def resolve(payload: dict[str, Any]) -> Any:
    query = str(payload.get("query", "")).strip()
    lowered = query.lower()
    if "unknown" in lowered:
        return _error("ERR_PRODUCT_NOT_IDENTIFIED", "未能识别该产品，请检查名称拼写或补充官网 URL", 422)
    if "mercury" in lowered:
        return {
            "candidates": [
                {"name": "Mercury", "website_url": "https://mercury.com", "category": "金融", "one_liner": "银行服务", "confidence": 0.8},
                {"name": "Mercury", "website_url": "https://mercury.io", "category": "工具", "one_liner": "开发工具", "confidence": 0.7},
            ],
            "needs_disambiguation": True,
        }
    return {
        "candidates": [
            {
                "name": "Notion",
                "website_url": "https://www.notion.com",
                "category": "一体化协作工作空间",
                "one_liner": "集笔记、文档、数据库于一体的协作工具",
                "confidence": 0.95,
            }
        ],
        "needs_disambiguation": False,
    }


@app.post("/api/v1/competitors/discover")
async def discover(_payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "candidates": [
            {"name": "Coda", "website_url": "https://coda.io", "reason": "同类别文档与数据库产品"},
            {"name": "ClickUp", "website_url": "https://clickup.com", "reason": "同类别项目管理产品"},
            {"name": "Obsidian", "website_url": "https://obsidian.md", "reason": "同类知识管理产品"},
        ]
    }


@app.post("/api/v1/competitors/validate")
async def validate(payload: dict[str, Any]) -> Any:
    url = str(payload.get("url", ""))
    if not url.startswith(("http://", "https://")) or "invalid" in url.lower():
        return _error("ERR_INVALID_COMPETITOR", "该 URL 无法访问，请确认后重试", 422, {"reason": "SOURCE_UNAVAILABLE"})
    return {"url": url, "title": "Mock Product Page"}


@app.post("/api/v1/jobs", status_code=201)
async def create_job(payload: dict[str, Any]) -> dict[str, Any]:
    job = _create_job(payload)
    return {
        "job_token": job["token"],
        "status": "queued",
        "report_access_token": None,
        "duplicate": False,
    }


@app.get("/api/v1/jobs/{token}")
async def get_job(token: str) -> Any:
    job = STATE["jobs"].get(token)
    if job is None:
        return _error("ERR_NOT_FOUND", "任务不存在", 404)
    _advance_job(job)
    units = [
        {"competitor_key": "main", "source_type": "official", "status": "ok" if job["units_done"] >= 1 else "running"},
        {"competitor_key": "main", "source_type": "pricing", "status": "ok" if job["units_done"] >= 2 else "pending"},
        {"competitor_key": "c1", "source_type": "pricing", "status": "ok" if job["units_done"] >= 3 else "pending"},
    ]
    return {
        "status": job["status"],
        "stage": job["stage"],
        "progress": {
            "stage": job["stage"],
            "completed_units": job["units_done"],
            "total_units": job["total_units"],
            "percent": job["percent"],
            "units": units,
        },
        "error": {"code": "CANCELLED", "message": "任务已取消", "stage": job["stage"]} if job["cancelled"] else None,
        "report_access_token": job["report_access_token"],
        "manage_token": job["manage_token"],
        "report_id": job["report_id"],
        "created_at": ISO_NOW,
        "started_at": ISO_NOW,
        "finished_at": ISO_NOW if job["status"] in ("succeeded", "partial_success", "failed", "cancelled") else None,
    }


@app.get("/api/v1/jobs/{token}/events")
async def job_events(token: str) -> Any:
    job = STATE["jobs"].get(token)
    if job is None:
        return _error("ERR_NOT_FOUND", "任务不存在", 404)

    async def stream():
        yield 'event: stage\ndata: {"stage": "collect"}\n\n'
        yield 'event: progress\ndata: {"stage": "collect", "percent": 50}\n\n'
        yield 'event: done\ndata: {"status": "succeeded"}\n\n'

    return StreamingResponse(stream(), media_type="text/event-stream")


@app.post("/api/v1/jobs/{token}/cancel")
async def cancel_job(token: str) -> Any:
    job = STATE["jobs"].get(token)
    if job is None:
        return _error("ERR_NOT_FOUND", "任务不存在", 404)
    job["cancelled"] = True
    job["status"] = "cancelled"
    job["stage"] = "queued"
    return {"status": "cancelled"}


def _manage_ok(report: dict[str, Any], manage_token: str | None) -> bool:
    return bool(manage_token) and manage_token == report["manage"]


@app.get("/api/v1/reports/{access_token}")
async def get_report(access_token: str) -> Any:
    report = _find_report(access_token)
    if report is None or report["deleted"]:
        return _error("ERR_REPORT_NOT_FOUND", "报告不存在或链接无效", 404)
    if report["revoked"]:
        return _error("ERR_SHARE_LINK_EXPIRED", "报告链接已失效或已过期", 410)
    return {
        "report_id": report["report_id"],
        "schema_version": "1.0",
        "generated_at": ISO_NOW,
        "content": report["content"],
    }


@app.post("/api/v1/reports/{access_token}/language")
async def switch_language(
    access_token: str,
    payload: dict[str, Any],
    x_manage_token: str | None = Header(default=None, alias="X-Manage-Token"),
) -> Any:
    report = _find_report(access_token)
    if report is None or report["deleted"]:
        return _error("ERR_REPORT_NOT_FOUND", "报告不存在或链接无效", 404)
    language = payload.get("language", "zh")
    localized = _content(language, report["report_id"])
    if _manage_ok(report, x_manage_token):
        report["content"] = localized
    return {
        "report_id": report["report_id"],
        "schema_version": "1.0",
        "generated_at": ISO_NOW,
        "content": localized,
    }


@app.get("/api/v1/reports/{access_token}/export")
async def export_report(access_token: str, format: str = Query(default="md")) -> Any:
    report = _find_report(access_token)
    if report is None or report["deleted"]:
        return _error("ERR_REPORT_NOT_FOUND", "报告不存在或链接无效", 404)
    if format == "json":
        return JSONResponse(report["content"])
    if format == "pdf":
        return Response(content=b"%PDF-1.4 mock", media_type="application/pdf")
    return Response(content="# Mock Export\n", media_type="text/markdown; charset=utf-8")


@app.patch("/api/v1/reports/{access_token}")
async def patch_report(
    access_token: str,
    payload: dict[str, Any],
    x_manage_token: str | None = Header(default=None, alias="X-Manage-Token"),
) -> Any:
    report = _find_report(access_token)
    if report is None or report["deleted"]:
        return _error("ERR_REPORT_NOT_FOUND", "报告不存在或链接无效", 404)
    if not _manage_ok(report, x_manage_token):
        return _error("ERR_MANAGE_TOKEN_INVALID", "管理凭证缺失或无效", 404)
    if payload.get("regenerate_access_link"):
        STATE["counters"]["report"] += 0  # no-op
        new_token = f"{access_token}-new"
        cloned = dict(report)
        cloned["access"] = new_token
        STATE["reports"][new_token] = cloned
        return {"report_id": report["report_id"], "access_token": new_token, "expires_at": report["expires_at"], "revoked": False}
    if payload.get("revoke"):
        report["revoked"] = True
        return {"report_id": report["report_id"], "access_token": None, "expires_at": report["expires_at"], "revoked": True}
    if payload.get("expires_at"):
        report["expires_at"] = payload["expires_at"]
    return {"report_id": report["report_id"], "access_token": access_token, "expires_at": report["expires_at"], "revoked": False}


@app.delete("/api/v1/reports/{access_token}", status_code=204)
async def delete_report(
    access_token: str,
    x_manage_token: str | None = Header(default=None, alias="X-Manage-Token"),
) -> Response:
    report = _find_report(access_token)
    if report is None or report["deleted"]:
        return _error("ERR_REPORT_NOT_FOUND", "报告不存在或链接无效", 404)
    if not _manage_ok(report, x_manage_token):
        return _error("ERR_MANAGE_TOKEN_INVALID", "管理凭证缺失或无效", 404)
    report["deleted"] = True
    STATE["history"] = [item for item in STATE["history"] if item is not report]
    return Response(status_code=204)


@app.post("/api/v1/reports/{access_token}/rerun", status_code=201)
async def rerun_report(
    access_token: str,
    x_manage_token: str | None = Header(default=None, alias="X-Manage-Token"),
) -> Any:
    report = _find_report(access_token)
    if report is None or report["deleted"]:
        return _error("ERR_REPORT_NOT_FOUND", "报告不存在或链接无效", 404)
    if not _manage_ok(report, x_manage_token):
        return _error("ERR_MANAGE_TOKEN_INVALID", "管理凭证缺失或无效", 404)
    job = _create_job({"product": {"name": report["subject_name"]}, "competitors": [], "options": {}})
    return {"job_token": job["token"], "status": "queued", "duplicate": False}


@app.get("/api/v1/me/reports")
async def history() -> dict[str, Any]:
    items = []
    for report in STATE["history"]:
        if report["deleted"]:
            continue
        items.append(
            {
                "report_id": report["report_id"],
                "title": f"{report['subject_name']} 竞品分析报告",
                "product_name": report["subject_name"],
                "competitor_names": report["competitor_names"],
                "created_at": report["created_at"],
                "expires_at": report["expires_at"],
                "access_token": report["access"],
                "link_active": not report["revoked"],
                "schema_version": "1.0",
            }
        )
    return {"reports": items}


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=9099)
    args = parser.parse_args()
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
