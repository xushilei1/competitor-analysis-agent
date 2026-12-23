"""工具层 HTTP 调用辅助：超时、有限重试（指数退避 + 抖动）、取消/超时检查。"""

from __future__ import annotations

import asyncio
import random
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import httpx

from app.tools.context import ToolContext

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
MAX_BACKOFF_S = 8.0
MAX_RETRY_AFTER_S = 10.0


class ToolCallFailure(Exception):
    """可预期的工具失败，由工具转换为 ToolResult.failure。"""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@asynccontextmanager
async def http_client(ctx: ToolContext) -> AsyncIterator[httpx.AsyncClient]:
    """复用 ctx.http（worker 共享连接池）；未提供时临时创建并关闭。"""
    if ctx.http is not None:
        yield ctx.http
        return
    async with httpx.AsyncClient(follow_redirects=False) as client:
        yield client


def _check_control(ctx: ToolContext) -> None:
    reason = ctx.stop_reason()
    if reason is not None:
        raise ToolCallFailure(reason, "工具调用被取消或超时")


def _backoff(attempt: int, retry_after: str | None = None) -> float:
    if retry_after:
        try:
            return min(max(float(retry_after), 0.0), MAX_RETRY_AFTER_S)
        except ValueError:
            pass
    base = min(0.5 * (2**attempt), MAX_BACKOFF_S)
    return base * random.uniform(0.8, 1.2)


async def _request_json(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    ctx: ToolContext,
    json: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout_s: float = 30.0,
    max_attempts: int = 3,
) -> Any:
    """带重试的 JSON 请求；失败抛出 ToolCallFailure。响应可为 dict 或 list。"""
    last_code = "SOURCE_UNAVAILABLE"
    last_message = ""
    for attempt in range(max_attempts):
        _check_control(ctx)
        try:
            response = await client.request(
                method,
                url,
                json=json,
                params=params,
                headers=headers,
                timeout=httpx.Timeout(timeout_s, connect=10.0),
            )
        except httpx.TimeoutException:
            last_code, last_message = "TIMEOUT", "请求超时"
            response = None
        except httpx.HTTPError as exc:
            last_code, last_message = "SOURCE_UNAVAILABLE", f"网络错误: {type(exc).__name__}"
            response = None

        if response is not None:
            if response.status_code == 200:
                try:
                    payload = response.json()
                except ValueError as exc:
                    raise ToolCallFailure("PARSE_FAILED", "响应不是合法 JSON") from exc
                if not isinstance(payload, (dict, list)):
                    raise ToolCallFailure("PARSE_FAILED", "响应结构不符合预期")
                return payload
            if response.status_code == 429:
                last_code, last_message = "RATE_LIMITED", "被上游限流"
            elif response.status_code in (401, 403):
                raise ToolCallFailure("BLOCKED", f"上游拒绝访问（HTTP {response.status_code}）")
            elif response.status_code in RETRYABLE_STATUS:
                last_code, last_message = "SOURCE_UNAVAILABLE", f"上游错误（HTTP {response.status_code}）"
            else:
                raise ToolCallFailure("SOURCE_UNAVAILABLE", f"上游返回 HTTP {response.status_code}")
            retry_after = response.headers.get("retry-after")
        else:
            retry_after = None

        if attempt + 1 < max_attempts:
            await asyncio.sleep(_backoff(attempt, retry_after))
    raise ToolCallFailure(last_code, last_message or "上游不可用")


async def get_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    ctx: ToolContext,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout_s: float = 30.0,
    max_attempts: int = 3,
) -> Any:
    return await _request_json(
        client,
        "GET",
        url,
        ctx=ctx,
        params=params,
        headers=headers,
        timeout_s=timeout_s,
        max_attempts=max_attempts,
    )


async def post_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    ctx: ToolContext,
    json: dict[str, Any],
    headers: dict[str, str] | None = None,
    timeout_s: float = 30.0,
    max_attempts: int = 3,
) -> dict[str, Any]:
    """POST JSON 并返回解析后的响应；失败抛出 ToolCallFailure。"""
    payload = await _request_json(
        client,
        "POST",
        url,
        ctx=ctx,
        json=json,
        headers=headers,
        timeout_s=timeout_s,
        max_attempts=max_attempts,
    )
    if not isinstance(payload, dict):
        raise ToolCallFailure("PARSE_FAILED", "响应结构不符合预期")
    return payload
