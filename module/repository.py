"""Data-access helpers for runtime state, history and dedup fingerprints."""

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from module.models import ChatProgress, DownloadHistory, MediaFingerprint


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def load_chat_progress(session: Session) -> Dict[int, Dict[str, Any]]:
    """Return ``{chat_id: {last_read_message_id, ids_to_retry}}``."""
    rows = session.scalars(select(ChatProgress)).all()
    return {
        int(row.chat_id): {
            "last_read_message_id": int(row.last_read_message_id or 0),
            "ids_to_retry": list(row.ids_to_retry or []),
        }
        for row in rows
    }


def save_chat_progress(
    session: Session,
    chat_id: int,
    last_read_message_id: int,
    ids_to_retry: Optional[Iterable[int]] = None,
) -> ChatProgress:
    """Upsert one chat's dynamic progress/retry state."""
    row = session.get(ChatProgress, chat_id)
    if row is None:
        row = ChatProgress(chat_id=chat_id)
        session.add(row)
    row.last_read_message_id = int(last_read_message_id or 0)
    row.ids_to_retry = sorted({int(item) for item in (ids_to_retry or [])})
    row.updated_at = _utcnow()
    return row


def record_download_history(
    session: Session,
    *,
    chat_id: int,
    message_id: int,
    status: str,
    file_name: Optional[str] = None,
    media_type: Optional[str] = None,
    file_size: Optional[int] = None,
    file_unique_id: Optional[str] = None,
    error: Optional[str] = None,
    task_id: Optional[str] = None,
    local_path: Optional[str] = None,
) -> DownloadHistory:
    """Insert or update a download_history row keyed by (chat_id, message_id)."""
    session.flush()
    row = session.scalars(
        select(DownloadHistory).where(
            DownloadHistory.chat_id == chat_id,
            DownloadHistory.message_id == message_id,
        )
    ).first()
    now = _utcnow()
    if row is None:
        row = DownloadHistory(
            chat_id=chat_id,
            message_id=message_id,
            created_at=now,
        )
        session.add(row)

    # Keep a successful record intact if a later run only skipped/failed.
    if row.status != "success" or status == "success":
        row.status = status
        row.error = error
        row.file_name = file_name or row.file_name
        row.media_type = media_type or row.media_type
        if file_size is not None:
            row.file_size = file_size
        if file_unique_id:
            row.file_unique_id = file_unique_id
        if task_id is not None:
            row.task_id = task_id
        if local_path:
            row.local_path = local_path
        if status in ("success", "failed", "skipped"):
            row.finished_at = now
    return row


def has_fingerprint(session: Session, file_unique_id: str) -> bool:
    """Check whether a file_unique_id was already archived."""
    if not file_unique_id:
        return False
    session.flush()
    return (
        session.scalars(
            select(MediaFingerprint.id).where(
                MediaFingerprint.file_unique_id == file_unique_id
            )
        ).first()
        is not None
    )


def add_fingerprint(
    session: Session,
    *,
    file_unique_id: str,
    chat_id: Optional[int] = None,
    message_id: Optional[int] = None,
    file_name: Optional[str] = None,
    local_path: Optional[str] = None,
    sha256: Optional[str] = None,
    source: str = "file_unique_id",
) -> Optional[MediaFingerprint]:
    """Insert a dedup fingerprint; idempotent on file_unique_id."""
    if not file_unique_id:
        return None
    session.flush()
    existing = session.scalars(
        select(MediaFingerprint).where(
            MediaFingerprint.file_unique_id == file_unique_id
        )
    ).first()
    if existing is not None:
        if sha256 and not existing.sha256:
            existing.sha256 = sha256
        return existing
    row = MediaFingerprint(
        file_unique_id=file_unique_id,
        sha256=sha256,
        chat_id=chat_id,
        message_id=message_id,
        file_name=file_name,
        local_path=local_path,
        source=source,
    )
    session.add(row)
    return row


def get_download_history(
    session: Session,
    chat_id: Optional[int] = None,
    status: Optional[str] = None,
    limit: int = 100,
) -> List[DownloadHistory]:
    """List recent download history with optional filters."""
    stmt = select(DownloadHistory)
    if chat_id is not None:
        stmt = stmt.where(DownloadHistory.chat_id == chat_id)
    if status is not None:
        stmt = stmt.where(DownloadHistory.status == status)
    stmt = stmt.order_by(DownloadHistory.created_at.desc()).limit(limit)
    return list(session.scalars(stmt).all())
