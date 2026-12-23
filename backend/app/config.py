"""应用配置：全部来自环境变量（设计文档 §13）。"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: Literal["local", "ci", "production"] = "local"
    database_url: str = "sqlite+aiosqlite:///./data/app.db"
    # PostgreSQL 专用：设置后所有表与 alembic_version 都建在该 schema 下（search_path = schema,public）
    db_schema: str = ""

    # 模型调用（M1 起使用）
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    llm_model_default: str = "deepseek-flash"
    llm_model_synthesis: str = "deepseek-flash"

    # 外部采集（M1 起使用）
    tavily_api_key: str = ""
    firecrawl_api_key: str = ""
    x_bearer_token: str = ""
    # Reddit 官方 OAuth（可选）：配置后 fetch_social 使用 oauth.reddit.com 搜索；留空则回退搜索+抓取
    reddit_client_id: str = ""
    reddit_client_secret: str = ""

    # 安全与限流
    ip_hash_salt: str
    rate_limit_daily_per_ip: int = 3
    session_concurrency: int = 2
    job_timeout_s: int = 900
    source_cache_ttl_h: int = 72
    report_retention_days: int = 30
    max_job_cost_usd: float = 0.50
    # 成本估算单价（美元 / 百万 token）；Q-5 定稿值，可用环境变量覆盖
    llm_price_input_per_m_usd: float = 0.27
    llm_price_output_per_m_usd: float = 1.10
    worker_mode: Literal["inline", "process"] = "inline"
    trusted_proxy_cidrs: str = ""

    # 匿名会话 Cookie
    anon_cookie_name: str = "anon_sid"
    anon_cookie_max_age_days: int = 180
    cookie_secure: bool = True
    # 仅当浏览器直连后端（跨域）时需要；逗号分隔的允许来源，例如 http://localhost:3000
    cors_allow_origins: str = ""

    # 告警阈值（设计文档 §13）
    alert_window_minutes: int = 15
    alert_min_samples: int = 5
    alert_source_success_rate_min: float = 0.5
    alert_failure_rate_max: float = 0.5
    alert_queue_depth_max: int = 20

    @field_validator("ip_hash_salt")
    @classmethod
    def _salt_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("IP_HASH_SALT 不能为空")
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
