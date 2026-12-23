"""运维指标接口：GET /metrics（JSON，聚合统计，不含正文/PII/密钥）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from app.services.alerts import evaluate_alerts
from app.services.metrics import collect_metrics

router = APIRouter(tags=["ops"])


@router.get("/metrics")
async def get_metrics(request: Request) -> dict[str, Any]:
    app = request.app
    metrics = await collect_metrics(app.state.sessionmaker, app.state.settings)
    metrics["alerts"] = await evaluate_alerts(app.state.sessionmaker, app.state.settings)
    return metrics
