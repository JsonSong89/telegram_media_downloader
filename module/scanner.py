"""Resource package scanner (channel message -> packages/package_items)."""

from datetime import datetime
from typing import Optional

from loguru import logger

from module.database import DatabaseError, get_database
from module.get_chat_history_v2 import get_chat_history_v2
from module.repository import (
    get_scan_state,
    refresh_package_totals,
    update_scan_state,
    upsert_package,
    upsert_package_item,
)

_MEDIA_ATTRS = (
    "audio",
    "photo",
    "video",
    "document",
    "voice",
    "video_note",
    "animation",
)


def extract_message_media(message):
    """Return (media_type, file_name, file_size, file_unique_id) or None."""
    for media_type in _MEDIA_ATTRS:
        media = getattr(message, media_type, None)
        if media is not None:
            return (
                media_type,
                getattr(media, "file_name", None),
                int(getattr(media, "file_size", 0) or 0),
                getattr(media, "file_unique_id", None),
            )
    return None


def _naive_local(value: Optional[datetime]) -> Optional[datetime]:
    """Normalize datetime to naive local time for comparisons."""
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone().replace(tzinfo=None)
    return value


# pylint: disable=R0914,R0912,R0915
async def scan_chat_package(
    client,
    chat_id: int,
    *,
    title: Optional[str] = None,
    limit: int = 0,
    offset_id: int = 0,
    package_type: str = "channel",
    anchor_message_id: int = 0,
    incremental: bool = True,
    min_id: int = 0,
    max_id: int = 0,
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
) -> dict:
    """Scan a chat's history into one resource package."""
    try:
        database = get_database()
    except DatabaseError as exc:
        raise RuntimeError("数据库未初始化，无法扫描") from exc

    start_date = _naive_local(start_date)
    end_date = _naive_local(end_date)

    if incremental and not offset_id:
        with database.session() as session:
            state = get_scan_state(session, chat_id)
            if state:
                offset_id = state["last_scanned_message_id"]
    if min_id and offset_id < min_id - 1:
        offset_id = min_id - 1

    if not title:
        try:
            chat = await client.get_chat(chat_id)
            title = getattr(chat, "title", None)
        except Exception as exc:  # pylint: disable=broad-except
            logger.debug(f"获取频道标题失败: {exc}")
    title = title or str(chat_id)

    scanned = 0
    indexed = 0
    last_message_id = offset_id
    try:
        with database.session() as session:
            update_scan_state(session, chat_id, status="scanning")
            package = upsert_package(
                session,
                chat_id=chat_id,
                anchor_message_id=anchor_message_id,
                package_type=package_type,
                title=title,
            )
            session.flush()
            package_id = package.id

        has_range_filter = bool(min_id or max_id or start_date or end_date)
        fetch_limit = 0 if has_range_filter else limit
        async for message in get_chat_history_v2(  # type: ignore
            client,
            chat_id,
            limit=fetch_limit,
            max_id=max_id or 0,
            offset_id=offset_id,
            reverse=True,
        ):
            message_date = _naive_local(getattr(message, "date", None))
            if min_id and message.id < min_id:
                continue
            if max_id and message.id > max_id:
                break
            if (start_date or end_date) and message_date is None:
                continue
            if end_date and message_date is not None and message_date > end_date:
                break
            if start_date and message_date is not None and message_date < start_date:
                continue
            scanned += 1
            last_message_id = max(last_message_id, message.id)
            media_info = extract_message_media(message)
            if not media_info:
                continue
            media_type, file_name, file_size, file_unique_id = media_info
            with database.session() as session:
                upsert_package_item(
                    session,
                    package_id=package_id,
                    chat_id=chat_id,
                    message_id=message.id,
                    file_unique_id=file_unique_id,
                    file_name=file_name,
                    media_type=media_type,
                    file_size=file_size,
                    message_date=message_date,
                )
            indexed += 1
            if limit and scanned >= limit:
                break

        with database.session() as session:
            refresh_package_totals(session, package_id)
            update_scan_state(
                session,
                chat_id,
                last_scanned_message_id=last_message_id,
                status="idle",
            )
    except Exception as exc:
        with database.session() as session:
            update_scan_state(session, chat_id, status="failed", error=str(exc))
        raise

    return {
        "package_id": package_id,
        "chat_id": chat_id,
        "scanned": scanned,
        "indexed": indexed,
        "last_scanned_message_id": last_message_id,
    }
