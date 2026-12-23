"""Persisted task helpers (task IDs, message job queue, crash recovery)."""

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from module.models import Task, utcnow


def next_task_key(session: Session, now: Optional[datetime] = None) -> str:
    """Generate next daily task key in ``MMDD-N`` format."""
    now = now or utcnow()
    prefix = now.strftime("%m%d")
    rows = session.scalars(
        select(Task.task_key).where(Task.task_key.like(f"{prefix}-%"))
    ).all()
    max_seq = 0
    for key in rows:
        if not key:
            continue
        try:
            max_seq = max(max_seq, int(key.split("-", 1)[1]))
        except (IndexError, ValueError):
            continue
    return f"{prefix}-{max_seq + 1}"


def upsert_task(
    session: Session,
    *,
    task_key: str,
    task_type: str,
    chat_id: int,
    status: str = "pending",
    payload: Optional[Dict[str, Any]] = None,
    total_count: int = 0,
    error: Optional[str] = None,
    error_type: Optional[str] = None,
) -> Task:
    """Create or update a task row keyed by task_key."""
    session.flush()
    row = session.scalars(select(Task).where(Task.task_key == task_key)).first()
    if row is None:
        row = Task(
            task_key=task_key,
            task_type=task_type,
            chat_id=int(chat_id),
            status=status,
            payload=payload,
            total_count=total_count,
            error=error,
            error_type=error_type,
        )
        session.add(row)
    else:
        row.task_type = task_type
        row.chat_id = int(chat_id)
        if row.status == "failed" and status in ("pending", "running"):
            row.retry_count = 0
            row.next_retry_at = None
            row.error_type = None
        row.status = status
        if payload is not None:
            row.payload = payload
        if total_count:
            row.total_count = total_count
        row.error = error
        if error_type is not None:
            row.error_type = error_type
        row.updated_at = utcnow()
        if status in ("success", "failed", "skipped"):
            row.finished_at = utcnow()
            row.next_retry_at = None
        else:
            row.finished_at = None
    return row


def update_task_status(
    session: Session,
    task_key: str,
    status: str,
    *,
    error: Optional[str] = None,
    success_count: Optional[int] = None,
    failed_count: Optional[int] = None,
    skipped_count: Optional[int] = None,
    progress_message_id: Optional[int] = None,
    error_type: Optional[str] = None,
    next_retry_at: Optional[datetime] = None,
    retry_count: Optional[int] = None,
) -> Optional[Task]:
    """Update a task's status/counters by task_key."""
    session.flush()
    row = session.scalars(select(Task).where(Task.task_key == task_key)).first()
    if row is None:
        return None
    row.status = status
    row.updated_at = utcnow()
    if error is not None:
        row.error = error
    if error_type is not None:
        row.error_type = error_type
    elif status in ("success", "skipped", "running"):
        row.error_type = None
    if next_retry_at is not None:
        row.next_retry_at = next_retry_at
    if retry_count is not None:
        row.retry_count = retry_count
    if success_count is not None:
        row.success_count = success_count
    if failed_count is not None:
        row.failed_count = failed_count
    if skipped_count is not None:
        row.skipped_count = skipped_count
    if progress_message_id is not None:
        row.progress_message_id = progress_message_id
    if status in ("success", "failed", "skipped"):
        row.finished_at = utcnow()
        row.next_retry_at = None
    elif status in ("pending", "running"):
        row.finished_at = None
        if next_retry_at is None:
            row.next_retry_at = None
    return row


def reset_interrupted_tasks(session: Session) -> Dict[str, int]:
    """Crash recovery: reset unfinished tasks on startup.

    - message jobs (download_message) in running -> pending (re-queued)
    - top-level batch/forward/listen tasks in running -> interrupted
    """
    session.flush()
    rows = session.scalars(
        select(Task).where(Task.status.in_(["pending", "running"]))
    ).all()
    requeued = 0
    interrupted = 0
    for row in rows:
        if row.task_type == "download_message":
            if row.status == "running":
                row.status = "pending"
                row.next_retry_at = None
                row.updated_at = utcnow()
                requeued += 1
        elif row.status == "running":
            row.status = "interrupted"
            row.updated_at = utcnow()
            interrupted += 1
    return {"requeued": requeued, "interrupted": interrupted}


def requeue_failed_message_jobs(
    session: Session, task_keys: Optional[List[str]] = None
) -> List[str]:
    """Reset failed download_message jobs to pending for retry.

    When ``task_keys`` is ``None`` all failed message jobs are requeued;
    an empty list is a no-op. Returns the requeued task keys.
    """
    session.flush()
    stmt = select(Task).where(
        Task.task_type == "download_message",
        Task.status == "failed",
    )
    if task_keys is not None:
        if not task_keys:
            return []
        stmt = stmt.where(Task.task_key.in_(task_keys))
    rows = list(
        session.scalars(stmt.order_by(Task.created_at.asc(), Task.id.asc())).all()
    )
    now = utcnow()
    requeued: List[str] = []
    for row in rows:
        row.status = "pending"
        row.error = None
        row.error_type = None
        row.retry_count = 0
        row.next_retry_at = None
        row.finished_at = None
        row.updated_at = now
        if row.task_key:
            requeued.append(row.task_key)
    session.flush()
    return requeued


def retry_scheduled_message_jobs(
    session: Session, task_keys: Optional[List[str]] = None
) -> List[str]:
    """Make scheduled pending download jobs immediately claimable."""
    session.flush()
    stmt = select(Task).where(
        Task.task_type == "download_message",
        Task.status == "pending",
        Task.next_retry_at.is_not(None),
    )
    if task_keys is not None:
        if not task_keys:
            return []
        stmt = stmt.where(Task.task_key.in_(task_keys))
    rows = list(
        session.scalars(stmt.order_by(Task.created_at.asc(), Task.id.asc())).all()
    )
    now = utcnow()
    requeued: List[str] = []
    for row in rows:
        row.retry_count = 0
        row.next_retry_at = None
        row.error = None
        row.error_type = None
        row.updated_at = now
        if row.task_key:
            requeued.append(row.task_key)
    session.flush()
    return requeued


def pause_message_jobs(
    session: Session, task_keys: Optional[List[str]] = None
) -> List[str]:
    """Move pending/running download_message jobs to paused."""
    session.flush()
    stmt = select(Task).where(
        Task.task_type == "download_message",
        Task.status.in_(["pending", "running"]),
    )
    if task_keys is not None:
        if not task_keys:
            return []
        stmt = stmt.where(Task.task_key.in_(task_keys))
    rows = list(
        session.scalars(stmt.order_by(Task.created_at.asc(), Task.id.asc())).all()
    )
    now = utcnow()
    keys: List[str] = []
    for row in rows:
        row.status = "paused"
        row.updated_at = now
        if row.task_key:
            keys.append(row.task_key)
    session.flush()
    return keys


def resume_message_jobs(
    session: Session,
    task_keys: Optional[List[str]] = None,
    active_keys: Optional[set] = None,
) -> List[str]:
    """Resume paused jobs: active ones go back to running, rest to pending."""
    session.flush()
    stmt = select(Task).where(
        Task.task_type == "download_message",
        Task.status == "paused",
    )
    if task_keys is not None:
        if not task_keys:
            return []
        stmt = stmt.where(Task.task_key.in_(task_keys))
    rows = list(
        session.scalars(stmt.order_by(Task.created_at.asc(), Task.id.asc())).all()
    )
    active = active_keys or set()
    now = utcnow()
    keys: List[str] = []
    for row in rows:
        row.status = "running" if row.task_key in active else "pending"
        row.next_retry_at = None
        row.finished_at = None
        row.updated_at = now
        if row.task_key:
            keys.append(row.task_key)
    session.flush()
    return keys


def get_task_retry_count(session: Session, task_key: str) -> Optional[int]:
    """Return persisted retry_count for a task_key, or None if missing."""
    session.flush()
    row = session.scalars(
        select(Task.retry_count).where(Task.task_key == task_key)
    ).first()
    return None if row is None else int(row or 0)


def schedule_task_retry(
    session: Session,
    task_key: str,
    delay_seconds: float,
    error: Optional[str],
    *,
    error_type: str = "transient",
) -> Optional[Task]:
    """Schedule a pending retry for a message job after delay_seconds."""
    session.flush()
    row = session.scalars(select(Task).where(Task.task_key == task_key)).first()
    if row is None:
        return None
    now = utcnow()
    row.retry_count = int(row.retry_count or 0) + 1
    row.status = "pending"
    row.error = error
    row.error_type = error_type
    row.next_retry_at = now + timedelta(seconds=max(0.0, delay_seconds))
    row.finished_at = None
    row.updated_at = now
    session.flush()
    return row


def get_task_status(session: Session, task_key: str) -> Optional[str]:
    """Return persisted task status for a task_key."""
    session.flush()
    return session.scalars(
        select(Task.status).where(Task.task_key == task_key)
    ).first()


def claim_pending_message_jobs(
    session: Session,
    limit: int = 1,
    exclude_keys: Optional[List[str]] = None,
) -> List[Task]:
    """Claim pending download_message jobs (MySQL: FOR UPDATE SKIP LOCKED)."""
    now = utcnow()
    stmt = (
        select(Task)
        .where(
            Task.task_type == "download_message",
            Task.status == "pending",
            or_(Task.next_retry_at.is_(None), Task.next_retry_at <= now),
        )
        .order_by(Task.created_at.asc(), Task.id.asc())
        .limit(limit)
    )
    if exclude_keys:
        stmt = stmt.where(
            or_(Task.task_key.is_(None), Task.task_key.notin_(exclude_keys))
        )
    dialect = session.bind.dialect.name if session.bind is not None else ""
    if dialect == "mysql":
        stmt = stmt.with_for_update(skip_locked=True)
    rows = list(session.scalars(stmt).all())
    for row in rows:
        row.status = "running"
        row.next_retry_at = None
        row.updated_at = now
    session.flush()
    return rows


def task_node_to_payload(node) -> Dict[str, Any]:
    """Serialize a TaskNode's durable fields for recovery."""
    task_type = getattr(getattr(node, "task_type", None), "name", "Download")
    return {
        "task_id": str(getattr(node, "task_id", "")),
        "chat_id": node.chat_id,
        "upload_telegram_chat_id": node.upload_telegram_chat_id,
        "from_user_id": node.from_user_id,
        "reply_message_id": node.reply_message_id,
        "download_filter": node.download_filter,
        "limit": node.limit,
        "start_offset_id": node.start_offset_id,
        "end_offset_id": node.end_offset_id,
        "topic_id": node.topic_id,
        "task_type": task_type,
    }


def payload_to_task_node(payload: Dict[str, Any]):
    """Rebuild a minimal TaskNode from persisted payload."""
    # pylint: disable=import-outside-toplevel
    from module.app import TaskNode, TaskType

    task_type_name = payload.get("task_type", "Download")
    try:
        task_type = TaskType[task_type_name]
    except KeyError:
        task_type = TaskType.Download
    return TaskNode(
        chat_id=payload.get("chat_id", 0),
        from_user_id=payload.get("from_user_id"),
        reply_message_id=payload.get("reply_message_id", 0) or 0,
        upload_telegram_chat_id=payload.get("upload_telegram_chat_id"),
        download_filter=payload.get("download_filter"),
        limit=payload.get("limit", 0),
        start_offset_id=payload.get("start_offset_id", 0),
        end_offset_id=payload.get("end_offset_id", 0),
        task_type=task_type,
        task_id=payload.get("task_id", ""),
        topic_id=payload.get("topic_id", 0),
    )
