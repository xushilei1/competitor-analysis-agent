"""抓取安全：URL 校验与 SSRF 防护（设计文档 §8.3，NFR-S2）。

- 仅允许 http / https，不允许带用户名密码的 URL；
- 端口白名单（80/443/8080/8443，可配置）；
- 解析 DNS 后校验全部 A/AAAA 记录，拒绝私网/回环/链路本地/组播/未指定/云元数据地址；
- 重定向由调用方在每一跳重新调用 validate_url。
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import time
from urllib.parse import urlsplit

import httpx

DEFAULT_ALLOWED_PORTS: frozenset[int] = frozenset({80, 443, 8080, 8443})

# 覆盖 RFC 私有/环回/链路本地/保留段之外常见的云元数据与特殊地址
_EXTRA_BLOCKED_V4 = (
    ipaddress.ip_network("169.254.0.0/16"),  # 链路本地 / 云元数据 169.254.169.254
    ipaddress.ip_network("100.64.0.0/10"),  # CGNAT
    ipaddress.ip_network("100.100.100.200/32"),  # 阿里云元数据
    ipaddress.ip_network("192.0.0.0/24"),  # IETF 协议分配（含 Oracle 元数据 192.0.0.192）
    ipaddress.ip_network("198.18.0.0/15"),  # 基准测试段
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("224.0.0.0/4"),  # 组播
    ipaddress.ip_network("240.0.0.0/4"),  # 保留
)
_EXTRA_BLOCKED_V6 = (
    ipaddress.ip_network("fd00:ec2::254/128"),  # AWS IPv6 元数据（已被 fc00::/7 覆盖，显式列出）
    ipaddress.ip_network("64:ff9b::/96"),  # NAT64（可能映射到私网 IPv4）
    ipaddress.ip_network("100::/64"),  # 废弃的保留段
)


# DNS-over-HTTPS 兜底：本机 DNS 被污染/异常时（解析结果落在保留地址），用可信 DoH 复核公网地址
_DOH_ENDPOINTS = ("https://cloudflare-dns.com/dns-query", "https://dns.google/resolve")
_DOH_TIMEOUT_S = 4.0
_DOH_CACHE_TTL_S = 300.0
_doh_cache: dict[str, tuple[float, list[str]]] = {}


class SSRFError(ValueError):
    """目标 URL 不安全或不符合抓取规则。"""


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return _is_blocked_ip(ip.ipv4_mapped)
        if ip in _EXTRA_BLOCKED_V6:
            return True
    else:
        if any(ip in net for net in _EXTRA_BLOCKED_V4 if ip.version == 4):
            return True

    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_unspecified
        or ip.is_reserved
    )


async def _resolve_host_doh(host: str) -> list[str]:
    """通过 DNS-over-HTTPS 解析公网地址（失败返回空列表；测试可 monkeypatch 本函数）。"""
    cached = _doh_cache.get(host)
    now = time.monotonic()
    if cached is not None and cached[0] > now:
        return list(cached[1])
    answers: list[str] = []
    headers = {"Accept": "application/dns-json"}
    try:
        async with httpx.AsyncClient(timeout=_DOH_TIMEOUT_S) as client:
            for endpoint in _DOH_ENDPOINTS:
                for record_type in ("A", "AAAA"):
                    try:
                        response = await client.get(
                            endpoint, params={"name": host, "type": record_type}, headers=headers
                        )
                    except httpx.HTTPError:
                        continue
                    if response.status_code != 200:
                        continue
                    try:
                        payload = response.json()
                    except ValueError:
                        continue
                    for answer in payload.get("Answer") or []:
                        data = answer.get("data")
                        if not isinstance(data, str):
                            continue
                        try:
                            ipaddress.ip_address(data)
                        except ValueError:
                            continue
                        if data not in answers:
                            answers.append(data)
                if answers:
                    break
    except Exception:  # noqa: BLE001 — DoH 不可用时视为无结果
        answers = []
    if answers:
        _doh_cache[host] = (now + _DOH_CACHE_TTL_S, list(answers))
    return answers


async def _resolve_host(host: str) -> list[str]:
    """解析主机名的全部 A/AAAA 地址（测试可 monkeypatch 本函数）。"""
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.run_in_executor(
            None, socket.getaddrinfo, host, None, 0, socket.SOCK_STREAM
        )
    except socket.gaierror as exc:
        raise SSRFError(f"无法解析主机名: {host}") from exc
    return sorted({str(info[4][0]) for info in infos})


async def validate_url(
    url: str,
    *,
    resolve: bool = True,
    allowed_ports: frozenset[int] = DEFAULT_ALLOWED_PORTS,
) -> str:
    """校验 URL 可被安全抓取；不通过时抛出 SSRFError，否则返回原 URL。"""
    if not url or len(url) > 2048:
        raise SSRFError("URL 为空或过长")

    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise SSRFError("仅允许 http / https 协议")
    if parts.username is not None or parts.password is not None:
        raise SSRFError("不接受带用户名密码的 URL")
    host = parts.hostname
    if not host:
        raise SSRFError("URL 缺少主机名")

    try:
        port = parts.port
    except ValueError as exc:
        raise SSRFError("URL 端口非法") from exc
    effective_port = port or (443 if parts.scheme == "https" else 80)
    if effective_port not in allowed_ports:
        raise SSRFError(f"端口不在允许范围内: {effective_port}")

    # 主机名为 IP 字面量时无需 DNS
    literal: str | None = None
    try:
        ip = ipaddress.ip_address(host)
        literal = str(ip)
    except ValueError:
        literal = None

    if literal is not None:
        if _is_blocked_ip(ipaddress.ip_address(literal)):
            raise SSRFError("目标地址属于内网/保留地址")
        return url

    if host.lower() in {"localhost", "localhost.localdomain"} or host.lower().endswith(
        (".localhost", ".local", ".internal")
    ):
        raise SSRFError("目标主机名指向本地/内网")

    if not resolve:
        return url

    addresses = await _resolve_host(host)
    if not addresses:
        raise SSRFError("主机没有可用地址")
    parsed: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for address in addresses:
        try:
            parsed.append(ipaddress.ip_address(address))
        except ValueError:
            raise SSRFError("无法解析目标地址") from None
    if any(_is_blocked_ip(ip) for ip in parsed):
        # 本地 DNS 可能被污染或异常（解析到保留地址）：用 DoH 复核；仅当 DoH 结果全部为公网地址时放行
        doh_addresses = await _resolve_host_doh(host)
        doh_ips: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
        for address in doh_addresses:
            try:
                doh_ips.append(ipaddress.ip_address(address))
            except ValueError:
                continue
        if doh_ips and not any(_is_blocked_ip(ip) for ip in doh_ips):
            return url
        raise SSRFError("目标地址解析到内网/保留地址")

    return url
