"""异步数据库引擎与会话工厂（本地 SQLite / 远程 PostgreSQL）。"""

from __future__ import annotations

import re
from pathlib import Path

from sqlalchemy import event
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.config import Settings

_SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


class Base(DeclarativeBase):
    pass


def validate_schema_name(schema: str) -> str:
    if schema and not _SCHEMA_RE.match(schema):
        raise ValueError(f"非法的 DB_SCHEMA: {schema!r}（仅允许小写字母/数字/下划线）")
    return schema


def _ensure_sqlite_dir(database_url: str) -> None:
    url = make_url(database_url)
    if url.get_backend_name() == "sqlite" and url.database and url.database != ":memory:":
        Path(url.database).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)


def create_engine_and_sessionmaker(
    settings: Settings,
) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    url = make_url(settings.database_url)
    kwargs: dict[str, object] = {"future": True, "pool_pre_ping": True}
    backend = url.get_backend_name()

    if backend == "sqlite":
        _ensure_sqlite_dir(settings.database_url)
        kwargs["connect_args"] = {"check_same_thread": False}
    elif backend == "postgresql" and settings.db_schema:
        schema = validate_schema_name(settings.db_schema)
        # 连接级 search_path：业务表与 alembic_version 均落在该 schema 下，与同库其他项目隔离
        kwargs["connect_args"] = {
            "server_settings": {"search_path": f"{schema},public"},
        }

    engine = create_async_engine(settings.database_url, **kwargs)

    if backend == "sqlite":

        @event.listens_for(engine.sync_engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:  # type: ignore[no-untyped-def]
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    sessionmaker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    return engine, sessionmaker


async def ensure_database_schema(engine: AsyncEngine, settings: Settings) -> None:
    """PostgreSQL：确保 DB_SCHEMA 指定的 schema 存在（幂等）。"""
    url = make_url(settings.database_url)
    if url.get_backend_name() != "postgresql" or not settings.db_schema:
        return
    schema = validate_schema_name(settings.db_schema)
    async with engine.begin() as conn:
        await conn.exec_driver_sql(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
