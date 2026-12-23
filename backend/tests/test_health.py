"""M0 完成条件：/healthz 可用、匿名会话 Cookie 下发与复用。"""

from __future__ import annotations

import hashlib
from http.cookies import SimpleCookie

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _cookie_value(set_cookie_header: str, name: str) -> str:
    jar: SimpleCookie = SimpleCookie()
    jar.load(set_cookie_header)
    return jar[name].value


def test_healthz_ok_and_issues_anon_cookie(client: TestClient, list_sessions) -> None:
    resp = client.get("/healthz")

    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}

    set_cookie = resp.headers.get("set-cookie", "")
    assert "anon_sid=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=Lax" in set_cookie
    assert "Path=/" in set_cookie
    assert "Max-Age=15552000" in set_cookie  # 180 天
    assert "Secure" not in set_cookie  # 测试配置 cookie_secure=False

    # 服务端只保存哈希，不保存明文 token
    token = _cookie_value(set_cookie, "anon_sid")
    sessions = list_sessions()
    assert len(sessions) == 1
    assert sessions[0].session_token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert sessions[0].session_token_hash != token
    assert token not in set_cookie.split("anon_sid=", 1)[0]


def test_secure_attribute_when_configured(tmp_path, list_sessions) -> None:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        app_env="production",
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 's.db').as_posix()}",
        ip_hash_salt="unit-test-salt",
        cookie_secure=True,
    )
    from app.db import Base, create_engine_and_sessionmaker
    import asyncio

    async def _create_schema() -> None:
        engine, _ = create_engine_and_sessionmaker(settings)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await engine.dispose()

    asyncio.run(_create_schema())

    with TestClient(create_app(settings)) as test_client:
        resp = test_client.get("/healthz")
    assert "Secure" in resp.headers.get("set-cookie", "")


def test_second_request_reuses_session(
    client: TestClient, list_sessions
) -> None:
    first = client.get("/healthz")
    assert "set-cookie" in first.headers

    second = client.get("/healthz")

    assert "set-cookie" not in second.headers  # 已有会话，不再下发新 Cookie
    assert len(list_sessions()) == 1


def test_unknown_cookie_token_creates_new_session(
    client: TestClient, list_sessions
) -> None:
    resp = client.get("/healthz", headers={"Cookie": "anon_sid=not-a-real-token"})

    assert resp.status_code == 200
    assert "anon_sid=" in resp.headers.get("set-cookie", "")
    sessions = list_sessions()
    assert len(sessions) == 1
    bogus_hash = hashlib.sha256(b"not-a-real-token").hexdigest()
    assert sessions[0].session_token_hash != bogus_hash
