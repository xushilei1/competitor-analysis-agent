"""请求上下文：trace_id、访问日志、兜底 500 包络。"""

from __future__ import annotations

import re
import time
from typing import Any

import structlog

from app.errors import ErrorCode, build_error_body
from app.observability import current_trace_id, elapsed_ms, get_logger, new_trace_id

logger = get_logger("app.request")

_TRACE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _json_bytes(payload: dict) -> bytes:
    import json

    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


class RequestContextMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = None
        for key, value in scope.get("headers", []):
            if key.lower() == b"x-request-id":
                candidate = value.decode("latin-1").strip()
                if _TRACE_ID_RE.match(candidate):
                    incoming = candidate
                break
        trace_id = incoming or new_trace_id()

        ctx_token = current_trace_id.set(trace_id)
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(trace_id=trace_id)

        started = time.perf_counter()
        status_code = 500
        response_started = False

        async def send_wrapper(message: dict) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_code = int(message["status"])
                headers = list(message.get("headers", []))
                if not any(k.lower() == b"x-request-id" for k, _ in headers):
                    headers.append((b"x-request-id", trace_id.encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:  # noqa: BLE001 — 兜底为统一错误包络，不泄露异常细节
            logger.exception("unhandled_exception", method=scope.get("method"), path=scope.get("path"))
            status_code = 500
            if not response_started:
                body = _json_bytes(
                    build_error_body(
                        ErrorCode.INTERNAL_ERROR, "服务暂时不可用，请稍后重试"
                    )
                )
                await send(
                    {
                        "type": "http.response.start",
                        "status": 500,
                        "headers": [
                            (b"content-type", b"application/json; charset=utf-8"),
                            (b"content-length", str(len(body)).encode("latin-1")),
                            (b"x-request-id", trace_id.encode("latin-1")),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
        finally:
            logger.info(
                "request_completed",
                method=scope.get("method"),
                path=scope.get("path"),
                status=status_code,
                duration_ms=elapsed_ms(started),
            )
            structlog.contextvars.clear_contextvars()
            current_trace_id.reset(ctx_token)
