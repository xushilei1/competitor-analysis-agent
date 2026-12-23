"""Alembic 迁移：upgrade head 建出全部表，downgrade base 可逆。"""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

BACKEND_DIR = Path(__file__).resolve().parents[1]

EXPECTED_TABLES = {
    "anonymous_sessions",
    "analysis_jobs",
    "job_events",
    "source_documents",
    "extraction_records",
    "reports",
    "report_links",
    "source_cache",
    "ip_daily_usage",
    "cost_events",
}


def _alembic_config(db_file: Path) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{db_file.as_posix()}")
    return cfg


def test_upgrade_head_creates_schema_and_downgrade_is_reversible(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db_file = tmp_path / "mig.db"
    cfg = _alembic_config(db_file)

    command.upgrade(cfg, "head")

    sync_engine = create_engine(f"sqlite:///{db_file.as_posix()}")
    try:
        tables = set(inspect(sync_engine).get_table_names())
        assert EXPECTED_TABLES <= tables
        assert "alembic_version" in tables

        # 关键唯一约束/索引存在
        job_indexes = {ix["name"] for ix in inspect(sync_engine).get_indexes("analysis_jobs")}
        assert "uq_analysis_jobs_session_idempotency_active" in job_indexes
        assert "ix_analysis_jobs_status_created_at" in job_indexes
        assert "ck_analysis_jobs_status" in {
            c["name"] for c in inspect(sync_engine).get_check_constraints("analysis_jobs")
        }
    finally:
        sync_engine.dispose()

    command.downgrade(cfg, "base")

    sync_engine = create_engine(f"sqlite:///{db_file.as_posix()}")
    try:
        remaining = set(inspect(sync_engine).get_table_names())
        assert remaining == {"alembic_version"}
    finally:
        sync_engine.dispose()
