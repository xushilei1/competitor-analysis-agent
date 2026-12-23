"""结构化日志（structlog JSON）与请求追踪上下文。

日志严禁出现密钥、完整 token、Cookie、报告正文（设计文档 §13）。
"""

from __future__ import annotations

import contextvars
import logging
import time
from typing import Any
from uuid import uuid4

import structlog

# 当前请求的 trace_id；由 RequestContextMiddleware 绑定。
current_trace_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "trace_id", default=None
)

# 键名包含任一子串即脱敏（大小写不敏感）。
SENSITIVE_KEY_PARTS = (
    "authorization",
    "cookie",
    "token",
    "api_key",
    "api-key",
    "apikey",
    "secret",
    "password",
    "prompt_text",
    "system_prompt",
    "user_prompt",
    "raw_prompt",
    "anon_sid",
)
# 精确匹配的敏感键
SENSITIVE_EXACT_KEYS = frozenset({"prompt", "messages"})

REDACTED = "[redacted]"

_configured = False


def _is_sensitive(key: str) -> bool:
    lowered = key.lower()
    if lowered.endswith("tokens"):
        # token 用量计数（input_tokens / output_tokens / cache_hit_tokens）不是密钥
        return False
    if lowered in SENSITIVE_EXACT_KEYS:
        return True
    return any(part in lowered for part in SENSITIVE_KEY_PARTS)


def redact_sensitive(
    _logger: Any, _method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    """递归脱敏日志事件中的敏感键，保留键名（便于排查）但清空值。"""
    redacted: dict[str, Any] = {}
    for key, value in event_dict.items():
        if _is_sensitive(str(key)):
            redacted[key] = REDACTED
        elif isinstance(value, dict):
            redacted[key] = redact_sensitive(_logger, _method_name, value)
        else:
            redacted[key] = value
    return redacted


def configure_logging(level: str = "INFO") -> None:
    """进程级 setup，可重复调用。"""
    global _configured
    logging.basicConfig(format="%(message)s", level=getattr(logging, level.upper(), logging.INFO))
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True, key="ts"),
            redact_sensitive,
            structlog.processors.JSONRenderer(ensure_ascii=False),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )
    _configured = True


def get_logger(name: str = "app") -> structlog.stdlib.BoundLogger:
    if not _configured:
        configure_logging()
    return structlog.get_logger(name)


def new_trace_id() -> str:
    return uuid4().hex


def elapsed_ms(started_at: float) -> int:
    return int((time.perf_counter() - started_at) * 1000)
