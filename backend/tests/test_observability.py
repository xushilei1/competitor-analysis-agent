"""日志脱敏与配置校验。"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.observability import REDACTED, redact_sensitive


def test_redact_sensitive_masks_sensitive_keys_recursively() -> None:
    event = {
        "event": "request_completed",
        "Authorization": "Bearer abc",
        "X-Manage-Token": "m-123",
        "anon_sid": "s-123",
        "job_token": "j-123",
        "deepseek_api_key": "sk-123",
        "nested": {"cookie": "anon_sid=raw", "status": 200},
        "headers": {"x-api-key": "k"},
        "path": "/healthz",
    }

    redacted = redact_sensitive(None, "info", event)

    assert redacted["event"] == "request_completed"
    assert redacted["path"] == "/healthz"
    for key in ("Authorization", "X-Manage-Token", "anon_sid", "job_token", "deepseek_api_key"):
        assert redacted[key] == REDACTED
    assert redacted["nested"] == {"cookie": REDACTED, "status": 200}
    assert redacted["headers"] == {"x-api-key": REDACTED}
    # 原始事件不被就地修改
    assert event["anon_sid"] == "s-123"


def test_logging_output_is_json_and_redacted(capsys) -> None:
    from app.observability import configure_logging, get_logger

    configure_logging()
    logger = get_logger("test")
    logger.info("hello", anon_sid="raw-session-secret", status=200)

    line = capsys.readouterr().out.strip().splitlines()[-1]
    payload = json.loads(line)
    assert payload["event"] == "hello"
    assert payload["anon_sid"] == REDACTED
    assert payload["status"] == 200
    assert "raw-session-secret" not in line


def test_settings_requires_ip_hash_salt(monkeypatch) -> None:
    monkeypatch.delenv("IP_HASH_SALT", raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_settings_rejects_blank_salt() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, ip_hash_salt="   ")  # type: ignore[call-arg]


def test_settings_defaults_match_design() -> None:
    settings = Settings(_env_file=None, ip_hash_salt="salt")  # type: ignore[call-arg]
    assert settings.database_url == "sqlite+aiosqlite:///./data/app.db"
    assert settings.rate_limit_daily_per_ip == 3
    assert settings.session_concurrency == 2
    assert settings.job_timeout_s == 900
    assert settings.source_cache_ttl_h == 72
    assert settings.report_retention_days == 30
    assert settings.max_job_cost_usd == 0.5
    assert settings.worker_mode == "inline"
    assert settings.anon_cookie_name == "anon_sid"
    assert settings.cookie_secure is True
    assert settings.llm_model_default == "deepseek-flash"
