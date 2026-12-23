"""错误包络与请求追踪。"""

from __future__ import annotations

from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.errors import AppError, ErrorCode
from app.main import create_app


def _assert_envelope(body: dict) -> dict:
    assert set(body.keys()) == {"error"}
    error = body["error"]
    assert {"code", "message", "details", "request_id"} <= set(error.keys())
    assert isinstance(error["message"], str) and error["message"]
    return error


def test_request_id_is_echoed_and_validated(client: TestClient) -> None:
    resp = client.get("/healthz", headers={"X-Request-ID": "trace_abc-123"})
    assert resp.headers["x-request-id"] == "trace_abc-123"

    # 非法字符（空格）不被信任，服务端重新生成
    resp2 = client.get("/healthz", headers={"X-Request-ID": "bad id with spaces"})
    assert resp2.headers["x-request-id"] != "bad id with spaces"
    assert len(resp2.headers["x-request-id"]) == 32


def test_unknown_route_returns_404_envelope(client: TestClient) -> None:
    resp = client.get("/does-not-exist")

    assert resp.status_code == 404
    error = _assert_envelope(resp.json())
    assert error["code"] == ErrorCode.NOT_FOUND
    assert error["request_id"] == resp.headers["x-request-id"]


def test_method_not_allowed_returns_405_envelope(client: TestClient) -> None:
    resp = client.post("/healthz")

    assert resp.status_code == 405
    error = _assert_envelope(resp.json())
    assert error["code"] == ErrorCode.METHOD_NOT_ALLOWED


def test_app_error_uses_envelope(app) -> None:
    @app.get("/_test/app-error")
    async def _raise_app_error():
        raise AppError(
            ErrorCode.INSUFFICIENT_COMPETITORS,
            "至少保留 1 个竞品",
            status_code=422,
            details={"min": 1},
        )

    with TestClient(app) as test_client:
        resp = test_client.get("/_test/app-error")

    assert resp.status_code == 422
    error = _assert_envelope(resp.json())
    assert error["code"] == ErrorCode.INSUFFICIENT_COMPETITORS
    assert error["message"] == "至少保留 1 个竞品"
    assert error["details"] == {"min": 1}


class _ValidationBody(BaseModel):
    name: str


def test_validation_error_uses_envelope(app) -> None:
    @app.post("/_test/validate")
    async def _validate(body: _ValidationBody):
        return {"ok": body.name}

    with TestClient(app) as test_client:
        resp = test_client.post("/_test/validate", json={})

    assert resp.status_code == 422
    error = _assert_envelope(resp.json())
    assert error["code"] == ErrorCode.VALIDATION_FAILED
    assert error["details"]["errors"][0]["loc"] == ["body", "name"]


def test_unexpected_error_returns_generic_500_without_leaking(app) -> None:
    @app.get("/_test/crash")
    async def _crash():
        raise RuntimeError("boom-secret-internal-detail")

    with TestClient(app, raise_server_exceptions=False) as test_client:
        resp = test_client.get("/_test/crash")

    assert resp.status_code == 500
    assert "boom-secret-internal-detail" not in resp.text
    error = _assert_envelope(resp.json())
    assert error["code"] == ErrorCode.INTERNAL_ERROR
