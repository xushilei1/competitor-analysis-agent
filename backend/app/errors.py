"""统一错误类型与错误包络（设计文档 §9，需求 §7.3 错误码）。

对外响应形状：
    {"error": {"code": "...", "message": "...", "details": {...}, "request_id": "..."}}
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.observability import current_trace_id, get_logger

logger = get_logger("app.errors")


class ErrorCode:
    """对外可展示的稳定错误码（需求文档 §7.3）。"""

    PRODUCT_NOT_IDENTIFIED = "ERR_PRODUCT_NOT_IDENTIFIED"
    PRODUCT_AMBIGUOUS = "ERR_PRODUCT_AMBIGUOUS"
    INVALID_COMPETITOR = "ERR_INVALID_COMPETITOR"
    INSUFFICIENT_COMPETITORS = "ERR_INSUFFICIENT_COMPETITORS"
    DAILY_LIMIT_REACHED = "ERR_DAILY_LIMIT_REACHED"
    QUOTA_EXCEEDED = "ERR_QUOTA_EXCEEDED"  # P2，本版本不返回
    JOB_DUPLICATE = "ERR_JOB_DUPLICATE"
    JOB_LIMIT_REACHED = "ERR_JOB_LIMIT_REACHED"
    JOB_TIMEOUT = "ERR_JOB_TIMEOUT"
    JOB_FAILED = "ERR_JOB_FAILED"
    REPORT_SCHEMA_INVALID = "ERR_REPORT_SCHEMA_INVALID"
    REPORT_NOT_FOUND = "ERR_REPORT_NOT_FOUND"
    MANAGE_TOKEN_INVALID = "ERR_MANAGE_TOKEN_INVALID"
    SHARE_LINK_EXPIRED = "ERR_SHARE_LINK_EXPIRED"
    FORBIDDEN = "ERR_FORBIDDEN"  # P2，本版本不返回

    # 通用传输层错误（非业务错误码）
    VALIDATION_FAILED = "ERR_VALIDATION_FAILED"
    NOT_FOUND = "ERR_NOT_FOUND"
    METHOD_NOT_ALLOWED = "ERR_METHOD_NOT_ALLOWED"
    INTERNAL_ERROR = "ERR_INTERNAL_ERROR"
    UPSTREAM_UNAVAILABLE = "ERR_UPSTREAM_UNAVAILABLE"


class AppError(Exception):
    """业务可预期错误：由全局 handler 转为统一包络。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 400,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details
        self.headers = headers


def build_error_body(
    code: str, message: str, details: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details or {},
            "request_id": current_trace_id.get(),
        }
    }


def error_response(
    code: str,
    message: str,
    *,
    status_code: int,
    details: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=build_error_body(code, message, details),
        headers=headers,
    )


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        return error_response(
            exc.code,
            exc.message,
            status_code=exc.status_code,
            details=exc.details,
            headers=exc.headers,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_error(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if exc.status_code == 404:
            code = ErrorCode.NOT_FOUND
        elif exc.status_code == 405:
            code = ErrorCode.METHOD_NOT_ALLOWED
        else:
            code = f"ERR_HTTP_{exc.status_code}"
        message = exc.detail if isinstance(exc.detail, str) else "请求失败"
        headers = getattr(exc, "headers", None)
        return error_response(code, message, status_code=exc.status_code, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = [
            {"loc": list(err.get("loc", [])), "msg": str(err.get("msg", ""))}
            for err in exc.errors()
        ]
        message = "请求参数校验失败"
        if errors:
            parts = []
            for err in errors[:3]:
                loc = ".".join(
                    str(part) for part in err["loc"] if part not in ("body", "query", "path")
                )
                parts.append(f"{loc}: {err['msg']}" if loc else err["msg"])
            message = f"请求参数校验失败：{'；'.join(parts)}"
        return error_response(
            ErrorCode.VALIDATION_FAILED,
            message,
            status_code=422,
            details={"errors": errors},
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected(_request: Request, exc: Exception) -> JSONResponse:
        logger.error("unhandled_error", exc_type=type(exc).__name__)
        return error_response(
            ErrorCode.INTERNAL_ERROR, "服务暂时不可用，请稍后重试", status_code=500
        )
