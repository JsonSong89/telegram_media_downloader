"""Persisted task helpers (task IDs, message job queue, crash recovery)."""

from datetime import datetime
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
        )
        session.add(row)
    else:
        row.task_type = task_type
        row.chat_id = int(chat_id)
        row.status = status
        if payload is not None:
            row.payload = payload
        if total_count:
            row.total_count = total_count
        row.error = error
        row.updated_at = utcnow()
        if status in ("success", "failed", "skipped"):
            row.finished_at = utcnow()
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
        row.finished_at = None
        row.updated_at = now
        if row.task_key:
            requeued.append(row.task_key)
    session.flush()
    return requeued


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
    stmt = (
        select(Task)
        .where(
            Task.task_type == "download_message",
            Task.status == "pending",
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
    now = utcnow()
    for row in rows:
        row.status = "running"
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
