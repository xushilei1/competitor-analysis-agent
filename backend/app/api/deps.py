"""API 层依赖注入。"""

from __future__ import annotations

from typing import AsyncIterator

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.services.products import ProductService


def get_settings_dep(request: Request) -> Settings:
    return request.app.state.settings


def get_product_service(request: Request) -> ProductService:
    return request.app.state.product_service


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.sessionmaker() as session:
        yield session


def get_anon_session_id(request: Request) -> str:
    session_id = getattr(request.state, "anon_session_id", None)
    if not session_id:
        # 匿名会话中间件应已为所有业务请求建立会话；缺失说明中间件未生效
        raise RuntimeError("anonymous session missing")
    return str(session_id)


def get_client_ip(request: Request) -> str:
    """仅当来自受信代理（TRUSTED_PROXY_CIDRS）时读取 X-Forwarded-For 最右非代理地址（设计文档 §8.2）。"""
    import ipaddress

    host = request.client.host if request.client else "0.0.0.0"
    settings = request.app.state.settings
    cidrs: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for raw in str(getattr(settings, "trusted_proxy_cidrs", "") or "").split(","):
        raw = raw.strip()
        if not raw:
            continue
        try:
            cidrs.append(ipaddress.ip_network(raw, strict=False))
        except ValueError:
            continue
    if not cidrs:
        return host

    def _is_trusted(value: str) -> bool:
        try:
            addr = ipaddress.ip_address(value)
        except ValueError:
            return False
        return any(addr in network for network in cidrs)

    if not _is_trusted(host):
        return host
    forwarded = request.headers.get("x-forwarded-for", "")
    parts = [part.strip() for part in forwarded.split(",") if part.strip()]
    for candidate in reversed(parts):
        if not _is_trusted(candidate):
            return candidate
    return host
