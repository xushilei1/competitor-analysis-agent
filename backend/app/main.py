"""FastAPI 入口：路由挂载、中间件、异常包络、inline worker 生命周期。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.api import competitors, health, jobs, me, ops, products, reports
from app.config import Settings, get_settings
from app.db import create_engine_and_sessionmaker, ensure_database_schema
from app.errors import register_exception_handlers
from app.llm.client import LLMService
from app.middleware.anonymous import AnonymousSessionMiddleware
from app.middleware.request_context import RequestContextMiddleware
from app.observability import configure_logging
from app.pipeline.orchestrator import JobOrchestrator
from app.services.products import ProductService
from app.services.alerts import run_alert_loop
from app.services.retention import run_retention_forever
from app.tools.cache import SourceCacheStore
from app.tools.defaults import build_default_registry
from app.worker import run_worker_forever


def create_app(settings: Settings | None = None, *, start_worker: bool = True) -> FastAPI:
    settings = settings or get_settings()
    configure_logging()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine, sessionmaker = create_engine_and_sessionmaker(app.state.settings)
        await ensure_database_schema(engine, app.state.settings)
        app.state.engine = engine
        app.state.sessionmaker = sessionmaker

        registry = build_default_registry(app.state.settings)
        llm = LLMService(app.state.settings)
        cache_store = SourceCacheStore(sessionmaker)
        app.state.registry = registry
        app.state.llm = llm
        app.state.product_service = ProductService(
            app.state.settings, llm, registry, cache_store
        )
        app.state.orchestrator = JobOrchestrator(
            app.state.settings, sessionmaker, registry, llm
        )

        stop_event = asyncio.Event()
        background_tasks: list[asyncio.Task] = []
        if start_worker and app.state.settings.worker_mode == "inline":
            background_tasks.append(
                asyncio.create_task(
                    run_worker_forever(sessionmaker, app.state.orchestrator, stop_event)
                )
            )
            background_tasks.append(
                asyncio.create_task(
                    run_retention_forever(sessionmaker, app.state.settings, stop_event)
                )
            )
            background_tasks.append(
                asyncio.create_task(
                    run_alert_loop(sessionmaker, app.state.settings, stop_event)
                )
            )
        try:
            yield
        finally:
            stop_event.set()
            for task in background_tasks:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
            await engine.dispose()

    app = FastAPI(
        title="Competitor Analysis Agent API",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.engine = None
    app.state.sessionmaker = None

    register_exception_handlers(app)

    # 默认同源部署（前端 Next rewrites 代理 /api/v1）；仅当配置 CORS_ALLOW_ORIGINS 时开启跨域
    cors_origins = [
        origin.strip()
        for origin in str(settings.cors_allow_origins or "").split(",")
        if origin.strip()
    ]
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    # add_middleware 后添加者位于外层：RequestContext 需要包住 AnonymousSession 以覆盖其日志与异常。
    app.add_middleware(AnonymousSessionMiddleware)
    app.add_middleware(RequestContextMiddleware)

    app.include_router(health.router)
    app.include_router(products.router)
    app.include_router(competitors.router)
    app.include_router(jobs.router)
    app.include_router(reports.router)
    app.include_router(me.router)
    app.include_router(ops.router)
    return app


def __getattr__(name: str):
    # 延迟构建：仅当 uvicorn 等通过 `app.main:app` 访问时才读取配置，
    # 避免单纯 import 本模块（如测试导入 create_app）就要求完整环境变量。
    if name == "app":
        application = create_app()
        globals()["app"] = application
        return application
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["create_app", "app"]
