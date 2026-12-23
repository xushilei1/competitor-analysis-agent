"""SSRF 防护（设计文档 §8.3，NFR-S2）。"""

from __future__ import annotations

import pytest

from app.tools import ssrf_guard
from app.tools.ssrf_guard import SSRFError, validate_url


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://127.0.0.1:8080/admin",
        "http://10.0.0.5/",
        "http://172.16.5.4/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.100.100.200/",
        "http://192.0.0.192/",
        "http://0.0.0.0/",
        "http://[::1]/",
        "http://[fc00::1]/",
        "http://[fe80::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://localhost/",
        "http://foo.localhost/",
        "http://service.internal/",
    ],
)
async def test_blocks_private_loopback_link_local_and_metadata(url: str) -> None:
    with pytest.raises(SSRFError):
        await validate_url(url, resolve=False)


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/file",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "http://user:pass@example.com/",
        "http://example.com:22/",
        "http://example.com:6379/",
        "http:///nohost",
        "",
        "http://" + "a" * 3000 + ".com/",
    ],
)
async def test_blocks_bad_schemes_userinfo_ports_and_length(url: str) -> None:
    with pytest.raises(SSRFError):
        await validate_url(url, resolve=False)


async def test_allows_public_ip_literal_without_dns() -> None:
    url = "https://93.184.216.34/pricing"
    assert await validate_url(url) == url


async def test_resolves_dns_and_rejects_hostname_pointing_to_private_ip(monkeypatch) -> None:
    async def fake_resolve(host: str) -> list[str]:
        return ["10.1.2.3", "93.184.216.34"]

    async def fake_doh(host: str) -> list[str]:
        return ["10.1.2.3"]

    monkeypatch.setattr(ssrf_guard, "_resolve_host", fake_resolve)
    monkeypatch.setattr(ssrf_guard, "_resolve_host_doh", fake_doh)
    with pytest.raises(SSRFError):
        await validate_url("https://evil.example.com/")


async def test_dns_poisoning_fallback_uses_doh_public_addresses(monkeypatch) -> None:
    async def fake_resolve(host: str) -> list[str]:
        return ["127.0.0.1"]  # 本地 DNS 被污染/异常

    async def fake_doh(host: str) -> list[str]:
        return ["151.101.1.140", "151.101.65.140"]  # 真实公网地址

    monkeypatch.setattr(ssrf_guard, "_resolve_host", fake_resolve)
    monkeypatch.setattr(ssrf_guard, "_resolve_host_doh", fake_doh)
    url = "https://www.reddit.com/"
    assert await validate_url(url) == url


async def test_dns_poisoning_fallback_still_blocks_when_doh_private_or_empty(monkeypatch) -> None:
    async def fake_resolve(host: str) -> list[str]:
        return ["127.0.0.1"]

    async def private_doh(host: str) -> list[str]:
        return ["192.168.1.10"]

    async def empty_doh(host: str) -> list[str]:
        return []

    monkeypatch.setattr(ssrf_guard, "_resolve_host", fake_resolve)
    monkeypatch.setattr(ssrf_guard, "_resolve_host_doh", private_doh)
    with pytest.raises(SSRFError):
        await validate_url("https://internal.example.com/")
    monkeypatch.setattr(ssrf_guard, "_resolve_host_doh", empty_doh)
    with pytest.raises(SSRFError):
        await validate_url("https://internal.example.com/")


async def test_resolves_dns_and_allows_public_hostname(monkeypatch) -> None:
    async def fake_resolve(host: str) -> list[str]:
        return ["93.184.216.34"]

    monkeypatch.setattr(ssrf_guard, "_resolve_host", fake_resolve)
    url = "https://example.com/pricing"
    assert await validate_url(url) == url
