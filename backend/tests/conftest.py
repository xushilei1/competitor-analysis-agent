"""共享测试夹具：每个测试使用独立的临时 SQLite 文件与测试配置。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import Settings
from app.db import Base, create_engine_and_sessionmaker
from app.main import create_app
from app.models import AnonymousSession


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    db_file = tmp_path / "test.db"
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        app_env="ci",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        ip_hash_salt="unit-test-salt",
        cookie_secure=False,
    )


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    async def _create_schema() -> None:
        engine, _ = create_engine_and_sessionmaker(settings)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await engine.dispose()

    asyncio.run(_create_schema())
    return create_app(settings, start_worker=False)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def list_sessions(settings: Settings):
    """返回函数：查询当前测试库中全部 anonymous_sessions 行。"""

    def _list() -> list[AnonymousSession]:
        async def _run() -> list[AnonymousSession]:
            engine, sessionmaker = create_engine_and_sessionmaker(settings)
            try:
                async with sessionmaker() as session:
                    return list((await session.scalars(select(AnonymousSession))).all())
            finally:
                await engine.dispose()

        return asyncio.run(_run())

    return _list
