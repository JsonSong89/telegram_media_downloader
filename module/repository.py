"""Data-access helpers for runtime state, history and dedup fingerprints."""

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import and_, delete as sa_delete, func, or_, select
from sqlalchemy.orm import Session

from module.models import (
    ChatProgress,
    DownloadHistory,
    KeywordRule,
    MediaFingerprint,
    Package,
    PackageItem,
    RuntimeState,
    ScanState,
)


def _utcnow() -> datetime:
    """Return naive UTC now."""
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


def upsert_package(
    session: Session,
    *,
    chat_id: int,
    anchor_message_id: int = 0,
    package_type: str = "channel",
    title: Optional[str] = None,
    status: Optional[str] = None,
) -> "Package":
    """Create or update a resource package."""
    session.flush()
    row = session.scalars(
        select(Package).where(
            Package.chat_id == chat_id,
            Package.anchor_message_id == anchor_message_id,
        )
    ).first()
    if row is None:
        row = Package(
            chat_id=chat_id,
            anchor_message_id=anchor_message_id,
            package_type=package_type,
            title=title,
            status=status or "indexed",
        )
        session.add(row)
    else:
        if title:
            row.title = title
        if status:
            row.status = status
        row.updated_at = _utcnow()
    return row


def upsert_package_item(
    session: Session,
    *,
    package_id: int,
    chat_id: int,
    message_id: int,
    file_unique_id: Optional[str] = None,
    file_name: Optional[str] = None,
    media_type: Optional[str] = None,
    file_size: int = 0,
    message_date: Optional[datetime] = None,
) -> "PackageItem":
    """Insert a package item idempotently."""
    session.flush()
    row = session.scalars(
        select(PackageItem).where(
            PackageItem.package_id == package_id,
            PackageItem.message_id == message_id,
        )
    ).first()
    if row is None:
        row = PackageItem(
            package_id=package_id,
            chat_id=chat_id,
            message_id=message_id,
            file_unique_id=file_unique_id,
            file_name=file_name,
            media_type=media_type,
            file_size=file_size or 0,
            message_date=message_date,
        )
        session.add(row)
    else:
        if file_name:
            row.file_name = file_name
        if media_type:
            row.media_type = media_type
        if file_size:
            row.file_size = file_size
        if file_unique_id:
            row.file_unique_id = file_unique_id
        if message_date:
            row.message_date = message_date
    return row


def refresh_package_totals(session: Session, package_id: int) -> "Package":
    """Recalculate package item count/size."""
    session.flush()
    row = session.get(Package, package_id)
    if row is None:
        raise ValueError(f"package {package_id} not found")
    items = session.scalars(
        select(PackageItem).where(PackageItem.package_id == package_id)
    ).all()
    row.total_items = len(items)
    row.total_size = sum(item.file_size or 0 for item in items)
    row.updated_at = _utcnow()
    return row


def list_packages(
    session: Session,
    *,
    chat_id: Optional[int] = None,
    status: Optional[str] = None,
    keyword: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
):
    """List resource packages with filters."""
    stmt = select(Package)
    if chat_id is not None:
        stmt = stmt.where(Package.chat_id == chat_id)
    if status:
        stmt = stmt.where(Package.status == status)
    if keyword:
        stmt = stmt.where(Package.title.like(f"%{keyword}%"))
    stmt = stmt.order_by(Package.updated_at.desc()).limit(limit).offset(offset)
    return list(session.scalars(stmt).all())


ARCHIVE_EXTENSIONS = (
    ".zip",
    ".rar",
    ".7z",
    ".tar",
    ".gz",
    ".tgz",
    ".bz2",
    ".xz",
    ".zst",
)

_KNOWN_MEDIA_TYPES = (
    "photo",
    "video",
    "animation",
    "audio",
    "voice",
    "video_note",
    "document",
)


def _normalize_type_tokens(value) -> List[str]:
    """Normalize comma-separated or iterable type tokens."""
    if not value:
        return []
    if isinstance(value, str):
        raw_items = value.split(",")
    else:
        raw_items = list(value)
    return [str(item).strip().lower() for item in raw_items if str(item).strip()]


def _media_type_expr():
    """Return non-null media_type expression for SQL comparisons."""
    return func.coalesce(PackageItem.media_type, "")


def _archive_condition():
    """Match document items whose file name looks like an archive."""
    name = func.lower(func.coalesce(PackageItem.file_name, ""))
    return and_(
        _media_type_expr() == "document",
        or_(*[name.like(f"%{ext}") for ext in ARCHIVE_EXTENSIONS]),
    )


def _media_type_condition(token: str):
    """Build SQL condition for a media type or category token."""
    token = token.strip().lower()
    media_type = _media_type_expr()
    simple_types = {
        "image": ("photo",),
        "photo": ("photo",),
        "图片": ("photo",),
        "video": ("video",),
        "视频": ("video",),
        "animation": ("animation",),
        "gif": ("animation",),
        "动图": ("animation",),
        "audio": ("audio", "voice"),
        "音频": ("audio", "voice"),
        "voice": ("voice",),
        "语音": ("voice",),
        "video_note": ("video_note",),
        "document": ("document",),
        "文档": ("document",),
    }
    values = simple_types.get(token)
    if values is not None:
        if len(values) == 1:
            return media_type == values[0]
        return media_type.in_(values)
    if token in ("archive", "压缩包"):
        return _archive_condition()
    if token in ("other", "其他"):
        return or_(media_type == "", media_type.notin_(_KNOWN_MEDIA_TYPES))
    return media_type == token


def _package_items_filters(
    package_id: int,
    keyword: Optional[str] = None,
    downloaded: Optional[bool] = None,
    types=None,
    exclude_types=None,
):
    """Build shared WHERE clauses for package item queries."""
    conditions = [PackageItem.package_id == package_id]
    if keyword:
        conditions.append(PackageItem.file_name.like(f"%{keyword}%"))
    if downloaded is not None:
        conditions.append(PackageItem.downloaded == (1 if downloaded else 0))
    type_tokens = _normalize_type_tokens(types)
    if type_tokens:
        conditions.append(or_(*[_media_type_condition(t) for t in type_tokens]))
    exclude_tokens = _normalize_type_tokens(exclude_types)
    if exclude_tokens:
        conditions.append(~or_(*[_media_type_condition(t) for t in exclude_tokens]))
    return conditions


def get_package_items(
    session: Session,
    package_id: int,
    limit: Optional[int] = None,
    offset: int = 0,
    keyword: Optional[str] = None,
    downloaded: Optional[bool] = None,
    order: str = "asc",
    cursor: Optional[int] = None,
    types=None,
    exclude_types=None,
):
    """List items of a package with keyset/offset pagination and filters."""
    conditions = _package_items_filters(
        package_id, keyword, downloaded, types, exclude_types
    )
    descending = order == "desc"
    if cursor is not None:
        if descending:
            conditions.append(PackageItem.message_id < cursor)
        else:
            conditions.append(PackageItem.message_id > cursor)
    order_by = (
        PackageItem.message_id.desc() if descending else PackageItem.message_id.asc()
    )
    stmt = select(PackageItem).where(*conditions).order_by(order_by)
    if offset and cursor is None:
        stmt = stmt.offset(offset)
    if limit is not None and limit > 0:
        stmt = stmt.limit(limit)
    return list(session.scalars(stmt).all())


def update_package_item_dates(
    session: Session, package_id: int, dates: Dict[int, datetime]
) -> int:
    """Fill missing message_date values for package items."""
    if not dates:
        return 0
    rows = session.scalars(
        select(PackageItem).where(
            PackageItem.package_id == package_id,
            PackageItem.message_id.in_(list(dates.keys())),
        )
    ).all()
    updated = 0
    for row in rows:
        if row.message_date is None and row.message_id in dates:
            row.message_date = dates[row.message_id]
            updated += 1
    return updated


def count_package_items(
    session: Session,
    package_id: int,
    keyword: Optional[str] = None,
    downloaded: Optional[bool] = None,
    types=None,
    exclude_types=None,
) -> int:
    """Count package items matching filters."""
    stmt = select(func.count()).select_from(PackageItem).where(
        *_package_items_filters(package_id, keyword, downloaded, types, exclude_types)
    )
    return int(session.scalar(stmt) or 0)


def get_package_item(
    session: Session, package_id: int, item_id: int
) -> Optional[PackageItem]:
    """Return one package item by id within a package."""
    row = session.get(PackageItem, item_id)
    if row is None or row.package_id != package_id:
        return None
    return row


def mark_package_items_downloaded(
    session: Session, chat_id: int, message_id: int
) -> int:
    """Mark package items matching a downloaded message as downloaded."""
    rows = session.scalars(
        select(PackageItem).where(
            PackageItem.chat_id == chat_id,
            PackageItem.message_id == message_id,
        )
    ).all()
    for row in rows:
        row.downloaded = True
    return len(rows)


def update_package(
    session: Session,
    package_id: int,
    *,
    title: Optional[str] = None,
    package_type: Optional[str] = None,
) -> Optional["Package"]:
    """Update editable package fields."""
    row = session.get(Package, package_id)
    if row is None:
        return None
    if title is not None:
        row.title = title
    if package_type is not None:
        row.package_type = package_type
    row.updated_at = _utcnow()
    return row


def delete_package(session: Session, package_id: int) -> Optional[int]:
    """Delete a package and all its items; return deleted item count or None."""
    row = session.get(Package, package_id)
    if row is None:
        return None
    result = session.execute(
        sa_delete(PackageItem).where(PackageItem.package_id == package_id)
    )
    deleted_items = int(getattr(result, "rowcount", 0) or 0)
    session.delete(row)
    return deleted_items


def prune_package_items(
    session: Session,
    package_id: int,
    *,
    min_id: Optional[int] = None,
    before_date: Optional[datetime] = None,
    keep_last: Optional[int] = None,
) -> int:
    """Delete old package items and refresh package totals."""
    deleted = 0
    if keep_last is not None and keep_last > 0:
        cutoff = session.scalars(
            select(PackageItem.message_id)
            .where(PackageItem.package_id == package_id)
            .order_by(PackageItem.message_id.desc())
            .offset(keep_last - 1)
            .limit(1)
        ).first()
        if cutoff is not None:
            result = session.execute(
                sa_delete(PackageItem).where(
                    PackageItem.package_id == package_id,
                    PackageItem.message_id < cutoff,
                )
            )
            deleted += int(getattr(result, "rowcount", 0) or 0)
    if min_id is not None:
        result = session.execute(
            sa_delete(PackageItem).where(
                PackageItem.package_id == package_id,
                PackageItem.message_id < min_id,
            )
        )
        deleted += int(getattr(result, "rowcount", 0) or 0)
    if before_date is not None:
        result = session.execute(
            sa_delete(PackageItem).where(
                PackageItem.package_id == package_id,
                PackageItem.message_date.is_not(None),
                PackageItem.message_date < before_date,
            )
        )
        deleted += int(getattr(result, "rowcount", 0) or 0)
    session.flush()
    refresh_package_totals(session, package_id)
    return deleted


def update_scan_state(
    session: Session,
    chat_id: int,
    *,
    last_scanned_message_id: Optional[int] = None,
    status: Optional[str] = None,
    error: Optional[str] = None,
) -> "ScanState":
    """Upsert per-chat scan cursor/status."""
    session.flush()
    row = session.scalars(
        select(ScanState).where(ScanState.chat_id == chat_id)
    ).first()
    if row is None:
        row = ScanState(chat_id=chat_id, last_scanned_message_id=0, status="idle")
        session.add(row)
    if last_scanned_message_id is not None:
        row.last_scanned_message_id = max(
            row.last_scanned_message_id or 0, int(last_scanned_message_id)
        )
    if status is not None:
        row.status = status
    row.error = error
    row.updated_at = _utcnow()
    return row


def get_scan_state(session: Session, chat_id: int) -> Optional[dict]:
    """Return scan state dict for a chat."""
    row = session.scalars(
        select(ScanState).where(ScanState.chat_id == chat_id)
    ).first()
    if row is None:
        return None
    return {
        "chat_id": row.chat_id,
        "last_scanned_message_id": row.last_scanned_message_id,
        "status": row.status,
        "error": row.error,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def save_keyword_rule(
    session: Session,
    *,
    group_name: str,
    required_keywords: Optional[Iterable[str]] = None,
    include_keywords: Optional[Iterable[str]] = None,
    exclude_keywords: Optional[Iterable[str]] = None,
    enabled: bool = True,
    rule_id: Optional[int] = None,
) -> "KeywordRule":
    """Create or update a keyword monitoring rule."""
    row = session.get(KeywordRule, rule_id) if rule_id else None
    if row is None:
        row = KeywordRule(group_name=group_name)
        session.add(row)
    row.group_name = group_name
    row.required_keywords = list(required_keywords or [])
    row.include_keywords = list(include_keywords or [])
    row.exclude_keywords = list(exclude_keywords or [])
    row.enabled = 1 if enabled else 0
    row.updated_at = _utcnow()
    return row


def list_keyword_rules(session: Session):
    """List keyword rules."""
    return list(session.scalars(select(KeywordRule).order_by(KeywordRule.id)).all())


def delete_keyword_rule(session: Session, rule_id: int) -> bool:
    """Delete a keyword rule by id."""
    row = session.get(KeywordRule, rule_id)
    if row is None:
        return False
    session.delete(row)
    return True


def match_keyword_rules(title: str, rules) -> bool:
    """Pure helper: whether title matches any enabled keyword rule."""
    text = (title or "").lower()
    for rule in rules:
        if not rule.enabled:
            continue
        required = [str(k).lower() for k in (rule.required_keywords or [])]
        include = [str(k).lower() for k in (rule.include_keywords or [])]
        exclude = [str(k).lower() for k in (rule.exclude_keywords or [])]
        if exclude and any(k in text for k in exclude):
            continue
        if required and not all(k in text for k in required):
            continue
        if include and not any(k in text for k in include):
            continue
        return True
    return False


def get_runtime_state(
    session: Session, key: str, default: Optional[str] = None
) -> Optional[str]:
    """Read a runtime state value by key."""
    row = session.get(RuntimeState, key)
    if row is None or row.value is None:
        return default
    return row.value


def set_runtime_state(session: Session, key: str, value: str) -> None:
    """Upsert a runtime state value."""
    row = session.get(RuntimeState, key)
    if row is None:
        row = RuntimeState(key=key, value=value)
        session.add(row)
    else:
        row.value = value
        row.updated_at = _utcnow()
    session.flush()
