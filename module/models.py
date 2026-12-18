"""SQLAlchemy ORM models for the unified MySQL database."""

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (
    BigInteger,
    DateTime,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    """Naive UTC timestamp for MySQL DATETIME(6)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    """Declarative base."""


# BigInteger primary keys do not autoincrement on SQLite; use Integer variant in tests.
_PK_TYPE = BigInteger().with_variant(Integer, "sqlite")


class Task(Base):
    """Persisted download/forward/listen task."""

    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(_PK_TYPE, primary_key=True, autoincrement=True)
    task_key: Mapped[Optional[str]] = mapped_column(
        String(64), unique=True, nullable=True
    )
    task_type: Mapped[str] = mapped_column(String(32), nullable=False, default="download")
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending", index=True
    )
    payload: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    total_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    success_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    progress_message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, onupdate=utcnow
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        Index("ix_tasks_status_created", "status", "created_at"),
        Index("ix_tasks_chat_created", "chat_id", "created_at"),
    )


class DownloadHistory(Base):
    """Per-message download history."""

    __tablename__ = "download_history"

    id: Mapped[int] = mapped_column(_PK_TYPE, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    message_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    file_unique_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    file_name: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    media_type: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    file_size: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending", index=True
    )
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    task_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    local_path: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        UniqueConstraint("chat_id", "message_id", name="uq_download_history_chat_msg"),
        Index("ix_download_history_file_unique_id", "file_unique_id"),
        Index("ix_download_history_chat_created", "chat_id", "created_at"),
        Index("ix_download_history_status_created", "status", "created_at"),
    )


class MediaFingerprint(Base):
    """Dedup fingerprint keyed by Telegram file_unique_id (sha256 for P2)."""

    __tablename__ = "media_fingerprints"

    id: Mapped[int] = mapped_column(_PK_TYPE, primary_key=True, autoincrement=True)
    file_unique_id: Mapped[str] = mapped_column(String(128), nullable=False)
    sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    chat_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    file_name: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    local_path: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    source: Mapped[str] = mapped_column(
        String(32), nullable=False, default="file_unique_id"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow
    )

    __table_args__ = (
        UniqueConstraint("file_unique_id", name="uq_media_fingerprints_unique_id"),
        Index("ix_media_fingerprints_sha256", "sha256"),
        Index("ix_media_fingerprints_chat_msg", "chat_id", "message_id"),
    )


class ChatProgress(Base):
    """Per-chat dynamic progress moved out of data.yaml."""

    __tablename__ = "chat_progress"

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    last_read_message_id: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0
    )
    ids_to_retry: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, onupdate=utcnow
    )
