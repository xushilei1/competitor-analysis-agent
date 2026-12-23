"""Alembic 环境：异步引擎（aiosqlite 本地 / asyncpg PostgreSQL）。

- 优先读取环境变量 DATABASE_URL / DB_SCHEMA；
- 未设置时自动加载 backend/.env（与 uvicorn 运行时的配置保持一致）；
- 最后回退到 alembic.ini 中的 sqlalchemy.url。
- PostgreSQL 设置了 DB_SCHEMA 时，先创建 schema，再在 search_path 下执行迁移。
"""

from __future__ import annotations

import asyncio
import os
import re
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from dotenv import dotenv_values
from sqlalchemy import pool
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.db import Base
from app import models  # noqa: F401 — 注册所有表到 Base.metadata

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_DOTENV_PATH = _BACKEND_DIR / ".env"
_DOTENV: dict[str, str | None] = (
    dotenv_values(_DOTENV_PATH) if _DOTENV_PATH.is_file() else {}
)

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

_SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def _database_url() -> str:
    # 优先级：显式环境变量 > 程序化/ini 配置 > backend/.env
    env_url = os.getenv("DATABASE_URL")
    if env_url:
        return env_url
    configured = (config.get_main_option("sqlalchemy.url") or "").strip()
    if configured:
        return configured
    dotenv_url = (_DOTENV.get("DATABASE_URL") or "").strip()
    if dotenv_url:
        return dotenv_url
    raise RuntimeError("未配置数据库连接：请设置 DATABASE_URL 或在 backend/.env 中配置")


def _db_schema() -> str:
    schema = (os.getenv("DB_SCHEMA") or _DOTENV.get("DB_SCHEMA") or "").strip()
    if schema and not _SCHEMA_RE.match(schema):
        raise ValueError(f"非法的 DB_SCHEMA: {schema!r}")
    return schema


def _is_postgres() -> bool:
    return make_url(_database_url()).get_backend_name() == "postgresql"


def run_migrations_offline() -> None:
    url = _database_url()
    kwargs: dict[str, object] = {}
    schema = _db_schema()
    if schema and _is_postgres():
        kwargs["version_table_schema"] = schema
        kwargs["include_schemas"] = True
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        render_as_batch=True,
        **kwargs,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    schema = _db_schema()
    if schema and connection.dialect.name == "postgresql":
        connection.exec_driver_sql(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
        connection.exec_driver_sql(f'SET search_path TO "{schema}", public')
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        render_as_batch=connection.dialect.name == "sqlite",
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    url = _database_url()
    kwargs: dict[str, object] = {"poolclass": pool.NullPool}
    schema = _db_schema()
    if schema and _is_postgres():
        kwargs["connect_args"] = {"server_settings": {"search_path": f"{schema},public"}}
    engine = create_async_engine(url, **kwargs)
    async with engine.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await engine.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
