"""SQLAlchemy 2.0 声明式实体（SPEC §3.2）。

JSON 字段（config_json / state_json / judge_json / metrics_json）统一用
Text 存序列化后的 JSON 字符串，序列化/反序列化由调用方负责。
时间统一 datetime.now(timezone.utc)（SPEC §0）。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import ForeignKey, Index, String, Text, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """所有 ORM 实体的声明式基类。"""


class AccountRow(Base):
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    platform: Mapped[str] = mapped_column(String(32), nullable=False)
    vertical: Mapped[str] = mapped_column(String(32), nullable=False)
    config_json: Mapped[str] = mapped_column(Text, nullable=False)  # AccountConfig JSON
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(nullable=False, default=_utcnow)


class ContentJobRow(Base):
    __tablename__ = "content_jobs"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    account_name: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    topic: Mapped[str] = mapped_column(Text, nullable=False, default="")
    state_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")  # PipelineState JSON
    judge_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    retry_count: Mapped[int] = mapped_column(nullable=False, default=0)
    publish_claim_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    publish_claimed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        nullable=False, default=_utcnow, onupdate=_utcnow
    )


class JobStatusEventRow(Base):
    """One durable status transition of a job.

    ``content_jobs`` only keeps the latest status, so without this append-only
    log the console can never show where a job actually spent its time or why
    it moved on.
    """

    __tablename__ = "job_status_events"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(
        ForeignKey("content_jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(nullable=False, default=_utcnow)


class PublishRecordRow(Base):
    __tablename__ = "publish_records"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(
        ForeignKey("content_jobs.id"), nullable=False, unique=True, index=True
    )
    platform: Mapped[str] = mapped_column(String(32), nullable=False)
    platform_post_id: Mapped[str] = mapped_column(String(128), nullable=False)
    published_at: Mapped[datetime] = mapped_column(nullable=False, default=_utcnow)
    metrics_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")  # Metrics JSON


def ensure_publish_record(
    session: Session,
    *,
    job_id: str,
    platform: str,
    platform_post_id: str,
    published_at: datetime,
    metrics_json: str,
) -> PublishRecordRow:
    """Return the one durable publish record, tolerating a concurrent insert."""
    existing = session.scalar(
        select(PublishRecordRow).where(PublishRecordRow.job_id == job_id)
    )
    if existing is not None:
        return existing

    record = PublishRecordRow(
        job_id=job_id,
        platform=platform,
        platform_post_id=platform_post_id,
        published_at=published_at,
        metrics_json=metrics_json,
    )
    try:
        with session.begin_nested():
            session.add(record)
            session.flush()
    except IntegrityError:
        existing = session.scalar(
            select(PublishRecordRow).where(PublishRecordRow.job_id == job_id)
        )
        if existing is not None:
            return existing
        raise
    return record


class AccountCredentialRow(Base):
    """Encrypted account login data and browser session state."""

    __tablename__ = "account_credentials"

    account_name: Mapped[str] = mapped_column(String(128), primary_key=True)
    platform: Mapped[str] = mapped_column(String(32), nullable=False)
    # Optional: a QR-code login yields a session without any typed identifier.
    login_identifier_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    password_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    storage_state_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    session_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="missing"
    )
    session_updated_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_login_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        nullable=False, default=_utcnow, onupdate=_utcnow
    )


class InteractiveLoginRow(Base):
    """Progress record for one operator-assisted browser login."""

    __tablename__ = "interactive_logins"
    __table_args__ = (
        Index(
            "uq_interactive_logins_active_account",
            "account_name",
            unique=True,
            sqlite_where=text("status IN ('pending', 'waiting_for_user')"),
            postgresql_where=text("status IN ('pending', 'waiting_for_user')"),
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    account_name: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        nullable=False, default=_utcnow, onupdate=_utcnow
    )
    finished_at: Mapped[datetime | None] = mapped_column(nullable=True)
