"""匿名会话中间件（设计文档 §8.1，需求 FR-011）。

- 浏览器 Cookie `anon_sid` 持有随机 token（HttpOnly; Secure; SameSite=Lax; Path=/）。
- 服务端 `anonymous_sessions` 只保存 token 的 SHA-256 哈希与 last_seen_at。
- 首次访问（无 Cookie 或 token 未知）时创建会话并在响应中下发 Cookie；
  已有会话时复用之，并按节流间隔更新 last_seen_at。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import AnonymousSession
from app.observability import get_logger
from app.services import tokens as token_service
from app.utils.ids import uuid7

logger = get_logger("app.middleware.anonymous")

# 已存在会话的 last_seen_at 更新节流，避免每个请求都写库。
TOUCH_INTERVAL_S = 300

# 不参与匿名会话的路径（文档与 OpenAPI 产物）。
SkippedPaths = ("/docs", "/redoc", "/openapi.json")

_set_cookie_header = b"set-cookie"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _parse_cookie(header_value: str, name: str) -> str | None:
    cookie: SimpleCookie = SimpleCookie()
    try:
        cookie.load(header_value)
    except Exception:  # noqa: BLE001 — 损坏的 Cookie 头按无 Cookie 处理
        return None
    morsel = cookie.get(name)
    return morsel.value if morsel else None


def _build_set_cookie(settings: Settings, token: str) -> bytes:
    max_age = settings.anon_cookie_max_age_days * 24 * 3600
    parts = [
        f"{settings.anon_cookie_name}={token}",
        "HttpOnly",
        "SameSite=Lax",
        "Path=/",
        f"Max-Age={max_age}",
    ]
    if settings.cookie_secure:
        parts.append("Secure")
    return "; ".join(parts).encode("latin-1")


class AnonymousSessionMiddleware:
    """纯 ASGI 中间件：不缓冲响应体，兼容后续 SSE。"""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path: str = scope.get("path", "")
        if path.startswith(SkippedPaths):
            await self.app(scope, receive, send)
            return

        app = scope["app"]
        settings: Settings = app.state.settings
        sessionmaker: async_sessionmaker[AsyncSession] = app.state.sessionmaker

        raw_cookie = self._cookie_header(scope)
        token = _parse_cookie(raw_cookie, settings.anon_cookie_name) if raw_cookie else None

        session_id, issued_token = await self._resolve_session(
            sessionmaker, settings, token
        )

        state = scope.setdefault("state", {})
        state["anon_session_id"] = session_id

        if issued_token is not None:
            cookie_bytes = _build_set_cookie(settings, issued_token)

            async def send_with_cookie(message: dict) -> None:
                if message["type"] == "http.response.start":
                    headers = list(message.get("headers", []))
                    headers.append((_set_cookie_header, cookie_bytes))
                    message = {**message, "headers": headers}
                await send(message)

            await self.app(scope, receive, send_with_cookie)
        else:
            await self.app(scope, receive, send)

    @staticmethod
    def _cookie_header(scope: dict) -> str | None:
        for key, value in scope.get("headers", []):
            if key.lower() == b"cookie":
                return value.decode("latin-1")
        return None

    async def _resolve_session(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        settings: Settings,
        token: str | None,
    ) -> tuple[str, str | None]:
        """返回 (session_id, 需要下发的 token 或 None)。"""
        now = _now()
        async with sessionmaker() as session:
            if token:
                token_hash = token_service.hash_token(token)
                existing = await session.scalar(
                    select(AnonymousSession).where(
                        AnonymousSession.session_token_hash == token_hash
                    )
                )
                if existing is not None:
                    last_seen = _as_utc(existing.last_seen_at)
                    if now - last_seen >= timedelta(seconds=TOUCH_INTERVAL_S):
                        existing.last_seen_at = now
                        await session.commit()
                    return existing.id, None

            new_token = token_service.generate_anon_session_token()
            row = AnonymousSession(
                id=uuid7(),
                session_token_hash=token_service.hash_token(new_token),
                last_seen_at=now,
            )
            session.add(row)
            await session.commit()
            logger.debug("anon_session_created", session_id=row.id)
            return row.id, new_token
