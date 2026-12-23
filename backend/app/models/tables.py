"""数据模型（设计文档 §7）。

约定：
- 主键 `id` 为 UUIDv7 字符串；所有表含 `created_at`（UTC）。
- 时间列统一带时区；SQLite 返回 naive datetime，业务层按 UTC 处理。
- 外键删除行为显式声明：随父行级联删除（ondelete="CASCADE"）。
"""

from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.utils.ids import uuid7


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class IdMixin:
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid7)


class CreatedAtMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


JOB_STATUSES = ("queued", "running", "succeeded", "partial_success", "failed", "cancelled")
SOURCE_STATUSES = ("ok", "partial", "unavailable", "no_data")
REPORT_STATUSES = ("active", "deleted")
REPORT_LINK_KINDS = ("access", "manage")
EXTRACTION_STATUSES = ("ok", "failed")

_ACTIVE_JOB_STATUSES = "status IN ('queued', 'running')"


class AnonymousSession(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "anonymous_sessions"

    session_token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class AnalysisJob(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "analysis_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN " + str(JOB_STATUSES),
            name="ck_analysis_jobs_status",
        ),
        Index("ix_analysis_jobs_status_created_at", "status", "created_at"),
        # 同一匿名会话对同一幂等键，在非终态下只能存在一个任务（设计文档 §7）
        Index(
            "uq_analysis_jobs_session_idempotency_active",
            "session_id",
            "idempotency_key",
            unique=True,
            sqlite_where=text(_ACTIVE_JOB_STATUSES),
            postgresql_where=text(_ACTIVE_JOB_STATUSES),
        ),
    )

    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("anonymous_sessions.id", ondelete="CASCADE"), nullable=False
    )
    ip_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    product_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    competitors_json: Mapped[list] = mapped_column(JSON, nullable=False)
    options_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    stage: Mapped[str | None] = mapped_column(String(32), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_detail_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    progress_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    job_token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)


class JobEvent(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "job_events"
    __table_args__ = (UniqueConstraint("job_id", "seq", name="uq_job_events_job_seq"),)

    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("analysis_jobs.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    payload_json: Mapped[dict] = mapped_column(JSON, nullable=False)


class SourceDocument(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "source_documents"
    __table_args__ = (
        CheckConstraint(
            "status IN " + str(SOURCE_STATUSES),
            name="ck_source_documents_status",
        ),
        UniqueConstraint(
            "job_id",
            "scope_key",
            "source_type",
            "platform",
            "url",
            name="uq_source_documents_unit_url",
        ),
        Index("ix_source_documents_job_id", "job_id"),
    )

    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("analysis_jobs.id", ondelete="CASCADE"), nullable=False
    )
    scope_key: Mapped[str] = mapped_column(String(64), nullable=False)
    source_type: Mapped[str] = mapped_column(String(16), nullable=False)
    platform: Mapped[str] = mapped_column(String(32), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    final_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    title: Mapped[str | None] = mapped_column(String(512), nullable=True)
    snippet: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fetched_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class ExtractionRecord(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "extraction_records"
    __table_args__ = (
        CheckConstraint(
            "status IN " + str(EXTRACTION_STATUSES),
            name="ck_extraction_records_status",
        ),
        UniqueConstraint(
            "job_id", "scope_key", "field_group", name="uq_extraction_records_unit"
        ),
        Index("ix_extraction_records_job_id", "job_id"),
    )

    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("analysis_jobs.id", ondelete="CASCADE"), nullable=False
    )
    scope_key: Mapped[str] = mapped_column(String(64), nullable=False)
    field_group: Mapped[str] = mapped_column(String(16), nullable=False)
    payload_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(32), nullable=True)


class Report(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "reports"
    __table_args__ = (
        CheckConstraint(
            "status IN " + str(REPORT_STATUSES),
            name="ck_reports_status",
        ),
        Index("ix_reports_session_id", "session_id"),
        Index("ix_reports_expires_at", "expires_at"),
    )

    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("analysis_jobs.id", ondelete="CASCADE"), nullable=False
    )
    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("anonymous_sessions.id", ondelete="CASCADE"), nullable=False
    )
    schema_version: Mapped[str] = mapped_column(String(16), nullable=False)
    content_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ReportLink(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "report_links"
    __table_args__ = (
        CheckConstraint(
            "kind IN " + str(REPORT_LINK_KINDS),
            name="ck_report_links_kind",
        ),
        Index("ix_report_links_report_id", "report_id"),
    )

    report_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("reports.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    token_prefix: Mapped[str] = mapped_column(String(8), nullable=False)
    # 仅 kind=access 使用：供创建浏览器通过 job_token 取回访问链接（M1 务实方案，
    # 校验仍走 token_hash；后续可改为服务端加密存储或由 job_token 中转访问）。
    token_plain: Mapped[str | None] = mapped_column(String(128), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    replaced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SourceCache(Base):
    __tablename__ = "source_cache"
    __table_args__ = (Index("ix_source_cache_expires_at", "expires_at"),)

    cache_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    tool_name: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    adapter_version: Mapped[str] = mapped_column(String(32), nullable=False)


class IpDailyUsage(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "ip_daily_usage"
    __table_args__ = (
        UniqueConstraint("ip_hash", "usage_date", name="uq_ip_daily_usage_ip_date"),
    )

    ip_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    usage_date: Mapped[date] = mapped_column(Date, nullable=False)
    generated_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class CostEvent(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "cost_events"
    __table_args__ = (Index("ix_cost_events_job_id", "job_id"),)

    job_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("analysis_jobs.id", ondelete="SET NULL"), nullable=True
    )
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    units: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
