"""独立 worker 进程入口（WORKER_MODE=process / Docker Compose worker 服务）。

运行：`cd backend && python -m app.worker_main`
- 轮询认领 queued 任务并执行流水线；
- 同时运行留存清理与告警评估循环；
- 收到 SIGINT / SIGTERM 后优雅停止。
"""

from __future__ import annotations

import asyncio
import contextlib
import signal

from app.config import get_settings
from app.db import create_engine_and_sessionmaker, ensure_database_schema
from app.llm.client import LLMService
from app.observability import configure_logging, get_logger
from app.pipeline.orchestrator import JobOrchestrator
from app.services.alerts import run_alert_loop
from app.services.retention import run_retention_forever
from app.tools.defaults import build_default_registry
from app.worker import run_worker_forever

logger = get_logger("app.worker_main")


async def run_worker_process() -> None:
    configure_logging()
    settings = get_settings()
    engine, sessionmaker = create_engine_and_sessionmaker(settings)
    await ensure_database_schema(engine, settings)
    registry = build_default_registry(settings)
    llm = LLMService(settings)
    orchestrator = JobOrchestrator(settings, sessionmaker, registry, llm)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    logger.info("worker_process_starting", worker_mode=settings.worker_mode)
    tasks = [
        asyncio.create_task(run_worker_forever(sessionmaker, orchestrator, stop_event)),
        asyncio.create_task(run_retention_forever(sessionmaker, settings, stop_event)),
        asyncio.create_task(run_alert_loop(sessionmaker, settings, stop_event)),
    ]
    try:
        await stop_event.wait()
    finally:
        for task in tasks:
            task.cancel()
        with contextlib.suppress(Exception):
            await asyncio.gather(*tasks, return_exceptions=True)
        await engine.dispose()
        logger.info("worker_process_stopped")


def main() -> None:
    try:
        asyncio.run(run_worker_process())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
