"""Downloads media from telegram."""
import asyncio
import logging
import os
import random
import shutil
import signal
import threading
import time
from typing import List, Optional, Tuple, Union

import pyrogram
from loguru import logger
from pyrogram.file_id import FileId
from pyrogram.types import Audio, Document, Photo, Video, VideoNote, Voice
from rich.logging import RichHandler

from module.app import Application, ChatDownloadConfig, DownloadStatus, TaskNode
from module.bot import start_download_bot, stop_download_bot
from module.database import DatabaseError, get_database, init_database
from module.repository import (
    add_fingerprint,
    get_runtime_state,
    has_fingerprint,
    mark_package_items_downloaded,
    record_download_history,
)
from module.notify import notify
from module.throttle import throttle
from module.task_control import register_active_job, unregister_active_job
from module.task_store import (
    claim_pending_message_jobs,
    get_task_retry_count,
    get_task_status,
    payload_to_task_node,
    reset_interrupted_tasks,
    schedule_task_retry,
    task_node_to_payload,
    update_task_status,
    upsert_task,
)
from module.download_stat import (
    DownloadState,
    get_download_state,
    set_download_result_status,
    set_download_state,
    update_download_status,
)
from module.get_chat_history_v2 import get_chat_history_v2
from module.language import _t
from module.pyrogram_extension import (
    HookClient,
    fetch_message,
    get_extension,
    media_extension,
    record_download_status,
    report_bot_download_status,
    reset_media_session,
    set_max_concurrent_transmissions,
    set_meta_data,
    update_cloud_upload_stat,
    upload_telegram_chat,
)
from module.web import init_web
from utils.format import truncate_filename, validate_title
from utils.log import LogFilter
from utils.meta import print_meta
from utils.meta_data import MetaData

logging.basicConfig(
    level=logging.INFO,
    format="%(message)s",
    datefmt="[%X]",
    handlers=[RichHandler()],
)

CONFIG_NAME = "config.yaml"
DATA_FILE_NAME = "data.yaml"
APPLICATION_NAME = "media_downloader"
app = Application(CONFIG_NAME, DATA_FILE_NAME, APPLICATION_NAME)

queue: asyncio.Queue = asyncio.Queue()
RETRY_TIME_OUT = 3
RETRY_BACKOFF_BASE = 10
CHUNK_SIZE = 1024 * 1024
MAX_FILE_REF_RETRIES = 3
AUTO_RETRY_MAX = 5
AUTO_RETRY_DELAYS = (60, 300, 900, 3600, 14400)
AUTO_RETRY_JITTER = 0.1
_processing_count = 0
_direct_queued_keys: set = set()
_FILE_REFERENCE_ERRORS = (
    pyrogram.errors.exceptions.bad_request_400.FileReferenceExpired,
    pyrogram.errors.exceptions.bad_request_400.FileReferenceInvalid,
    pyrogram.errors.exceptions.bad_request_400.FileReferenceEmpty,
)

logging.getLogger("pyrogram.session.session").addFilter(LogFilter())
logging.getLogger("pyrogram.client").addFilter(LogFilter())

logging.getLogger("pyrogram").setLevel(logging.WARNING)


class _PartialMediaInvalidError(OSError):
    """Raised when downloaded/resumed media fails size verification."""


class _DownloadStoppedError(Exception):
    """Raised when a user stops/cancels a download before publication."""


_FORMAT_ALIASES = {
    ("audio", "mpeg"): "mp3",
    ("audio", "mp4"): "m4a",
    ("audio", "x-wav"): "wav",
    ("text", "plain"): "txt",
    ("video", "quicktime"): "mov",
    ("video", "x-matroska"): "mkv",
    ("video", "x-msvideo"): "avi",
    ("image", "jpeg"): "jpg",
}


def _check_download_finish(media_size: int, download_path: str, ui_file_name: str):
    """Check download task if finish

    Parameters
    ----------
    media_size: int
        The size of the downloaded resource
    download_path: str
        Resource download hold path
    ui_file_name: str
        Really show file name

    """
    download_size = os.path.getsize(download_path)
    if not media_size or media_size == download_size:
        logger.success(f"{_t('Successfully downloaded')} - {ui_file_name}")
    else:
        logger.warning(
            f"{_t('Media downloaded with wrong size')}: "
            f"{download_size}, {_t('actual')}: "
            f"{media_size}, {_t('file name')}: {ui_file_name}"
        )
        backup_path = download_path + ".bak"
        try:
            os.replace(download_path, backup_path)
            logger.warning(
                f"{_t('Media downloaded with wrong size')} -> backup: {backup_path}"
            )
        except OSError:
            if os.path.exists(download_path):
                os.remove(download_path)
        raise _PartialMediaInvalidError(
            f"size mismatch: {download_size}/{media_size}"
        )


def _move_to_download_path(temp_download_path: str, download_path: str):
    """Move file to download path

    Parameters
    ----------
    temp_download_path: str
        Temporary download path

    download_path: str
        Download path

    """

    directory, _ = os.path.split(download_path)
    os.makedirs(directory, exist_ok=True)
    try:
        os.replace(temp_download_path, download_path)
        return
    except OSError:
        pass
    part_path = download_path + ".part"
    try:
        shutil.copyfile(temp_download_path, part_path)
        os.replace(part_path, download_path)
        os.remove(temp_download_path)
    except Exception:
        if os.path.exists(part_path):
            try:
                os.remove(part_path)
            except OSError:
                pass
        raise


def _partial_path(temp_file_name: str) -> str:
    """Return resumable partial file path for a temp target."""
    return temp_file_name + ".temp"


def _partial_size(temp_file_name: str) -> int:
    """Return bytes already written to the resumable partial file."""
    try:
        return os.path.getsize(_partial_path(temp_file_name))
    except OSError:
        return 0


def _set_node_error(node: TaskNode, message_id, error: Optional[str]) -> None:
    """Store last error globally and per-message for shared batch nodes."""
    node.last_error = error
    if message_id is None:
        return
    key = int(message_id)
    if error is None:
        node.last_errors.pop(key, None)
    else:
        node.last_errors[key] = error


def _set_node_skip_reason(node: TaskNode, message_id, reason: Optional[str]) -> None:
    """Store last skip reason globally and per-message."""
    node.last_skip_reason = reason
    if message_id is None:
        return
    key = int(message_id)
    if reason is None:
        node.last_skip_reasons.pop(key, None)
    else:
        node.last_skip_reasons[key] = reason


def _get_node_error(node: TaskNode, message_id) -> Optional[str]:
    """Read per-message error with fallback to shared field."""
    if message_id is None:
        return node.last_error
    return node.last_errors.get(int(message_id), node.last_error)


def _free_bytes(path: str) -> int:
    """Return free bytes on the filesystem containing path."""
    probe = os.path.dirname(path) or "."
    while probe and not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    try:
        return shutil.disk_usage(probe or ".").free
    except OSError:
        return -1


def _check_disk_space(
    temp_file_name: str, file_name: str, media_size: int, existing: int
) -> Optional[str]:
    """Return error message if there is not enough space for the download."""
    if media_size <= 0:
        return None
    needed = max(0, media_size - existing)
    if needed <= 0:
        return None
    margin = 16 * 1024 * 1024
    for path in (_partial_path(temp_file_name), file_name):
        free = _free_bytes(path)
        if 0 <= free < needed + margin:
            return (
                f"insufficient disk space for {path}: "
                f"free={free}, need={needed + margin}"
            )
    return None


async def _stream_media_to_temp(
    client: pyrogram.Client,
    media,
    message_id: int,
    temp_file_name: str,
    media_size: int,
    ui_file_name: str,
    task_start_time: float,
    node: TaskNode,
) -> str:
    """Stream media into ``<temp>.temp`` from existing offset, supporting resume."""
    part_path = _partial_path(temp_file_name)
    os.makedirs(os.path.dirname(part_path), exist_ok=True)
    existing = _partial_size(temp_file_name)
    if media_size and existing > media_size:
        os.remove(part_path)
        existing = 0
    if media_size and existing == media_size:
        return part_path

    file_id_obj = FileId.decode(media.file_id)
    offset_chunks = existing // CHUNK_SIZE
    skip = existing % CHUNK_SIZE
    written = existing
    if existing:
        await update_download_status(
            existing,
            media_size,
            message_id,
            ui_file_name,
            task_start_time,
            node,
            client,
        )

    with open(part_path, "ab" if existing else "wb") as file:
        async for chunk in client.get_file(
            file_id_obj, media_size, 0, offset_chunks
        ):
            if skip:
                chunk = chunk[skip:]
                skip = 0
            if not chunk:
                continue
            file.write(chunk)
            file.flush()
            written += len(chunk)
            await update_download_status(
                written,
                media_size,
                message_id,
                ui_file_name,
                task_start_time,
                node,
                client,
            )

    if media_size and written != media_size:
        raise _PartialMediaInvalidError(
            f"incomplete download: {written}/{media_size}"
        )
    return part_path


def _message_job_key(node: TaskNode, message_id: int) -> str:
    """Build durable task_key for one message job."""
    task_id = str(node.task_id or "")
    if task_id:
        return f"{task_id}:{message_id}"
    return f"msg:{node.chat_id}:{message_id}"


def _task_status_from_download(status: DownloadStatus) -> str:
    """Map DownloadStatus to persisted task status."""
    if status is DownloadStatus.SuccessDownload:
        return "success"
    if status is DownloadStatus.SkipDownload:
        return "skipped"
    if status is DownloadStatus.FailedDownload:
        return "failed"
    return "running"


def _classify_error(error: Optional[str]) -> str:
    """Classify a download error as transient (retryable) or permanent."""
    text = (error or "").lower()
    if not text:
        return "permanent"
    permanent_markers = (
        "badrequest",
        "size verification failed",
        "size mismatch",
        "insufficient disk space",
        "message not found",
        "stopped by user",
        "media missing",
        "file reference expired after",
        "not supported",
        "no_media",
    )
    if any(marker in text for marker in permanent_markers):
        return "permanent"
    transient_markers = (
        "oserror",
        "timeout",
        "timed out",
        "session",
        "not started",
        "failed to invoke",
        "connection",
        "network",
        "floodwait",
        "retry exhausted",
        "dc",
        "server",
        "temporar",
    )
    if any(marker in text for marker in transient_markers):
        return "transient"
    return "permanent"


def _retry_delay_seconds(retry_count: int) -> float:
    """Return exponential backoff delay with jitter for retry number."""
    index = max(0, min(retry_count - 1, len(AUTO_RETRY_DELAYS) - 1))
    base = float(AUTO_RETRY_DELAYS[index])
    jitter = random.uniform(1 - AUTO_RETRY_JITTER, 1 + AUTO_RETRY_JITTER)
    return base * jitter


def _media_dc_id(media) -> Optional[int]:
    """Decode the target DC id from a media object's file_id."""
    if media is None:
        return None
    try:
        dc_id = FileId.decode(media.file_id).dc_id
        return int(dc_id) if dc_id is not None else None
    except Exception:  # pylint: disable=broad-except
        return None


def _is_session_error(exc: BaseException) -> bool:
    """Whether an exception indicates a stuck/disconnected media session."""
    text = str(exc).lower()
    return (
        "is not started" in text
        or "failed to invoke" in text
        or ("session" in text and ("starting" in text or "stopped" in text))
    )


def _schedule_job_retry(
    task_key: str,
    error: str,
    *,
    error_type: str = "transient",
    final_error: Optional[str] = None,
) -> Tuple[str, int, float]:
    """Persist a delayed retry or mark failed when retries are exhausted."""
    try:
        database = get_database()
    except DatabaseError:
        return "unavailable", 0, 0.0
    try:
        with database.session() as session:
            current = get_task_retry_count(session, task_key)
            if current is None:
                return "missing", 0, 0.0
            if error_type != "transient":
                update_task_status(
                    session, task_key, "failed", error=error, error_type=error_type
                )
                return "failed", current, 0.0
            if current >= AUTO_RETRY_MAX:
                update_task_status(
                    session,
                    task_key,
                    "failed",
                    error=final_error or error,
                    error_type="transient",
                )
                return "exhausted", current, 0.0
            retry_count = current + 1
            delay = _retry_delay_seconds(retry_count)
            schedule_task_retry(
                session, task_key, delay, error, error_type="transient"
            )
            return "scheduled", retry_count, delay
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning(f"排期自动重试失败: {exc}")
        return "unavailable", 0, 0.0


def _handle_failed_download(
    node: TaskNode, message_id: int, error: Optional[str]
) -> str:
    """Route a failed download to delayed retry or terminal failure."""
    error_text = error or "download failed"
    error_type = _classify_error(error_text)
    if error_type == "transient":
        outcome, retry_count, delay = _schedule_job_retry(
            _message_job_key(node, message_id), error_text
        )
        if outcome == "scheduled":
            logger.warning(
                f"Message[{message_id}] 可恢复错误，已排期第 {retry_count} 次"
                f"自动重试（{delay:.0f}s 后）: {error_text}"
            )
            return "scheduled"
        if outcome == "exhausted":
            logger.error(
                f"Message[{message_id}] 自动重试已达上限 "
                f"{AUTO_RETRY_MAX} 次: {error_text}"
            )
    _finish_message_job(
        node,
        message_id,
        DownloadStatus.FailedDownload,
        error=error_text,
        error_type=error_type,
    )
    return "failed"


def _persist_message_job(
    node: TaskNode, message: pyrogram.types.Message, status: str = "running"
) -> bool:
    """Persist a queued message download job; skip already-successful jobs."""
    try:
        database = get_database()
    except DatabaseError:
        return True
    payload = task_node_to_payload(node)
    payload["message_id"] = message.id
    task_key = _message_job_key(node, message.id)
    try:
        with database.session() as session:
            if get_task_status(session, task_key) == "success":
                return False
            upsert_task(
                session,
                task_key=task_key,
                task_type="download_message",
                chat_id=app.resolve_storage_chat_id(node.chat_id),
                status=status,
                payload=payload,
                total_count=1,
            )
        return True
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning(f"持久化下载任务失败: {exc}")
        return True


def _mark_message_job_running(node: TaskNode, message_id: int) -> None:
    """Mark a message job as actively running and clear stale errors."""
    try:
        database = get_database()
    except DatabaseError:
        return
    try:
        with database.session() as session:
            update_task_status(
                session,
                _message_job_key(node, message_id),
                "running",
                error="",
                progress_message_id=message_id,
            )
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning(f"标记任务 running 失败: {exc}")


def _mark_message_job_pending(
    node: TaskNode,
    message_id: int,
    error: Optional[str] = None,
    error_type: Optional[str] = None,
) -> None:
    """Reset a message job back to pending."""
    try:
        database = get_database()
    except DatabaseError:
        return
    try:
        with database.session() as session:
            update_task_status(
                session,
                _message_job_key(node, message_id),
                "pending",
                error=error,
                error_type=error_type,
            )
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning(f"重置下载任务为 pending 失败: {exc}")


def _mark_message_job_paused(
    node: TaskNode, message_id: int, error: Optional[str] = None
) -> None:
    """Persist a message job as paused."""
    try:
        database = get_database()
    except DatabaseError:
        return
    try:
        with database.session() as session:
            update_task_status(
                session,
                _message_job_key(node, message_id),
                "paused",
                error=error,
            )
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning(f"标记下载任务为 paused 失败: {exc}")


async def _wait_if_message_job_paused(
    node: TaskNode, message_id: int
) -> bool:
    """Wait while the persisted job is paused; return False if shutting down."""
    task_key = _message_job_key(node, message_id)
    while app.is_running and not node.is_stop_transmission:
        try:
            database = get_database()
        except DatabaseError:
            return True
        try:
            with database.session() as session:
                status = get_task_status(session, task_key)
        except Exception:  # pylint: disable=broad-except
            return True
        if status != "paused":
            return True
        await asyncio.sleep(0.5)
    return False


def _finish_message_job(
    node: TaskNode,
    message_id: int,
    status: DownloadStatus,
    error: Optional[str] = None,
    error_type: Optional[str] = None,
) -> None:
    """Update persisted message job status, counters and error."""
    try:
        database = get_database()
    except DatabaseError:
        return
    task_status = _task_status_from_download(status)
    error_text = (
        "" if status is not DownloadStatus.FailedDownload else (error or "")
    )
    try:
        with database.session() as session:
            update_task_status(
                session,
                _message_job_key(node, message_id),
                task_status,
                error=error_text,
                error_type=error_type,
                success_count=1 if status is DownloadStatus.SuccessDownload else 0,
                failed_count=1 if status is DownloadStatus.FailedDownload else 0,
                skipped_count=1 if status is DownloadStatus.SkipDownload else 0,
                progress_message_id=message_id,
            )
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning(f"更新下载任务状态失败: {exc}")


def _recover_tasks_on_startup() -> None:
    """Reset unfinished persisted tasks on startup."""
    try:
        database = get_database()
    except DatabaseError:
        return
    try:
        with database.session() as session:
            stats = reset_interrupted_tasks(session)
        logger.info(
            f"任务恢复完成：待重新排队 {stats['requeued']}，"
            f"中断的任务 {stats['interrupted']}"
        )
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning(f"任务恢复失败: {exc}")


def _restore_runtime_state() -> None:
    """Restore persisted runtime flags such as global pause state."""
    try:
        database = get_database()
    except DatabaseError:
        return
    try:
        with database.session() as session:
            state = get_runtime_state(session, "download_state")
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning(f"读取运行状态失败: {exc}")
        return
    if state == DownloadState.StopDownload.name:
        set_download_state(DownloadState.StopDownload)
        logger.info("恢复上次暂停状态：下载保持暂停")


def _claim_next_pending_job(exclude_keys: Optional[List[str]] = None):
    """Claim one pending message job from the database."""
    try:
        database = get_database()
    except DatabaseError:
        return None
    with database.session() as session:
        rows = claim_pending_message_jobs(
            session, limit=1, exclude_keys=exclude_keys
        )
        if not rows:
            return None
        return {
            "task_key": rows[0].task_key,
            "payload": dict(rows[0].payload or {}),
        }


def _mark_job_failed(
    task_key: str, error: str, error_type: str = "permanent"
) -> None:
    """Mark a persisted job failed with error message."""
    try:
        database = get_database()
    except DatabaseError:
        return
    try:
        with database.session() as session:
            update_task_status(
                session, task_key, "failed", error=error, error_type=error_type
            )
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning(f"标记任务失败状态出错: {exc}")


async def pending_queue_loop(client: pyrogram.client.Client):
    """Claim persisted pending message jobs with bounded queue and retry."""
    while app.is_running:
        try:
            if (
                throttle.is_cooling_down()
                or get_download_state() is DownloadState.StopDownload
            ):
                await asyncio.sleep(0.5)
                continue
            capacity = max(1, int(app.max_download_task or 1))
            if queue.qsize() + _processing_count >= capacity:
                await asyncio.sleep(0.2)
                continue
            blocked = list(_direct_queued_keys)
            job = _claim_next_pending_job(exclude_keys=blocked)
            if job is None:
                await asyncio.sleep(0.5)
                continue
            task_key = job["task_key"]
            try:
                payload = job["payload"]
                message_id = payload.get("message_id")
                node = payload_to_task_node(payload)
                node.client = client
                message = await client.get_messages(
                    chat_id=node.chat_id, message_ids=message_id
                )
                if not message or getattr(message, "empty", False):
                    _mark_job_failed(task_key, "message not found")
                else:
                    node.total_task += 1
                    node.download_status[message_id] = DownloadStatus.Downloading
                    node.is_running = True
                    await queue.put((message, node))
            except Exception as job_exc:  # pylint: disable=broad-except
                outcome, retry_count, delay = _schedule_job_retry(
                    task_key,
                    f"queue retry: {job_exc}",
                    error_type="transient",
                    final_error=f"queue failed after retries: {job_exc}",
                )
                if outcome == "scheduled":
                    logger.warning(
                        f"待处理任务队列异常（第 {retry_count} 次，{delay:.0f}s 后重试）: "
                        f"{job_exc}"
                    )
                elif outcome == "exhausted":
                    logger.error(f"待处理任务队列重试耗尽: {job_exc}")
                elif outcome == "unavailable":
                    _mark_job_failed(
                        task_key, f"queue failed: {job_exc}", "transient"
                    )
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(f"待处理任务队列异常: {exc}")
        await asyncio.sleep(0.2)


def _extract_media_info(message: pyrogram.types.Message):
    """Return (media_type, file_unique_id) for the first matching media type."""
    for media_type in app.media_types or [
        "audio",
        "photo",
        "video",
        "document",
        "voice",
        "video_note",
    ]:
        media = getattr(message, media_type, None)
        if media is not None:
            return media_type, getattr(media, "file_unique_id", None)
    return None, None


def _fingerprint_exists(file_unique_id: Optional[str]) -> bool:
    """Check whether file_unique_id already archived (global dedup)."""
    if not file_unique_id:
        return False
    try:
        database = get_database()
    except DatabaseError:
        return False
    with database.session() as session:
        return has_fingerprint(session, file_unique_id)


def _record_download_result(
    node: TaskNode,
    message: pyrogram.types.Message,
    download_status: DownloadStatus,
    file_name: Optional[str],
):
    """Persist download history and dedup fingerprint."""
    try:
        database = get_database()
    except DatabaseError:
        return
    media_type, file_unique_id = _extract_media_info(message)
    file_size = None
    if file_name and os.path.exists(file_name):
        file_size = os.path.getsize(file_name)
    status_map = {
        DownloadStatus.SuccessDownload: "success",
        DownloadStatus.SkipDownload: "skipped",
        DownloadStatus.FailedDownload: "failed",
        DownloadStatus.Downloading: "downloading",
    }
    status_str = status_map.get(download_status, "unknown")
    try:
        with database.session() as session:
            record_download_history(
                session,
                chat_id=app.resolve_storage_chat_id(node.chat_id),
                message_id=int(message.id),
                status=status_str,
                file_name=os.path.basename(file_name) if file_name else None,
                media_type=media_type,
                file_size=file_size,
                file_unique_id=file_unique_id,
                local_path=file_name,
                task_id=str(node.task_id) if node.task_id else None,
            )
            skip_reason = node.last_skip_reasons.get(
                int(message.id), node.last_skip_reason
            )
            mark_downloaded = download_status is DownloadStatus.SuccessDownload or (
                download_status is DownloadStatus.SkipDownload
                and skip_reason in ("exists", "dedup")
            )
            if mark_downloaded:
                mark_package_items_downloaded(
                    session,
                    app.resolve_storage_chat_id(node.chat_id),
                    int(message.id),
                )
            if download_status is DownloadStatus.SuccessDownload and file_unique_id:
                add_fingerprint(
                    session,
                    file_unique_id=file_unique_id,
                    chat_id=app.resolve_storage_chat_id(node.chat_id),
                    message_id=int(message.id),
                    file_name=os.path.basename(file_name) if file_name else None,
                    local_path=file_name,
                )
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning(f"记录下载历史失败: {exc}")


def _check_timeout(retry: int, _: int):
    """Check if message download timeout, then add message id into failed_ids

    Parameters
    ----------
    retry: int
        Retry download message times

    message_id: int
        Try to download message 's id

    """
    if retry == 2:
        return True
    return False


def _can_download(
    _type: str, file_formats: dict, file_format: Optional[str], media=None
) -> bool:
    """
    Check if the given file format can be downloaded.

    Parameters
    ----------
    _type: str
        Type of media object.
    file_formats: dict
        Dictionary containing the list of file_formats
        to be downloaded for `audio`, `document` & `video`
        media types
    file_format: str
        Format of the current file to be downloaded.
    media: optional
        Media object used to inspect the original filename suffix.

    Returns
    -------
    bool
        True if the file format can be downloaded else False.
    """
    if _type in ["audio", "document", "video"]:
        allowed = {str(item).strip().lower().lstrip(".") for item in file_formats[_type]}
        if "all" in allowed:
            return True
        candidates = set()
        if file_format:
            normalized = str(file_format).strip().lower().lstrip(".")
            candidates.add(normalized)
            subtype = normalized.split(";", 1)[0].strip()
            candidates.add(subtype)
            alias = _FORMAT_ALIASES.get((_type, subtype))
            if alias:
                candidates.add(alias)
        if media is not None:
            extension = media_extension(media)
            if extension:
                candidates.add(extension)
        if candidates.isdisjoint(allowed):
            return False
    return True


def _is_exist(file_path: str) -> bool:
    """
    Check if a file exists and it is not a directory.

    Parameters
    ----------
    file_path: str
        Absolute path of the file to be checked.

    Returns
    -------
    bool
        True if the file exists else False.
    """
    return not os.path.isdir(file_path) and os.path.exists(file_path)


# pylint: disable = R0912


def _resolve_dirname(chat_id: Union[int, str], message: pyrogram.types.Message) -> str:
    """Resolve download directory name; Saved Messages keeps the ``me`` folder."""
    if message.chat and message.chat.title:
        return validate_title(f"{message.chat.title}")
    if str(chat_id).lower() == "me" or (
        app.self_user_id is not None and str(chat_id) == str(app.self_user_id)
    ):
        return "me"
    return validate_title(f"{chat_id}")


async def _get_media_meta(
    chat_id: Union[int, str],
    message: pyrogram.types.Message,
    media_obj: Union[Audio, Document, Photo, Video, VideoNote, Voice],
    _type: str,
) -> Tuple[str, str, Optional[str]]:
    """Extract file name and file id from media object.

    Parameters
    ----------
    media_obj: Union[Audio, Document, Photo, Video, VideoNote, Voice]
        Media object to be extracted.
    _type: str
        Type of media object.

    Returns
    -------
    Tuple[str, str, Optional[str]]
        file_name, file_format
    """
    if _type in ["audio", "document", "video"]:
        # pylint: disable = C0301
        file_format: Optional[str] = media_obj.mime_type.split("/")[-1]  # type: ignore
    else:
        file_format = None

    file_name = None
    temp_file_name = None
    dirname = _resolve_dirname(chat_id, message)

    if message.date:
        datetime_dir_name = message.date.strftime(app.date_format)
    else:
        datetime_dir_name = "0"

    if _type in ["voice", "video_note"]:
        # pylint: disable = C0209
        file_format = media_obj.mime_type.split("/")[-1]  # type: ignore
        file_save_path = app.get_file_save_path(_type, dirname, datetime_dir_name)
        file_name = "{} - {}_{}.{}".format(
            message.id,
            _type,
            media_obj.date.isoformat(),  # type: ignore
            file_format,
        )
        file_name = validate_title(file_name)
        temp_file_name = os.path.join(app.temp_save_path, dirname, file_name)

        file_name = os.path.join(file_save_path, file_name)
    else:
        file_name = getattr(media_obj, "file_name", None)
        caption = getattr(message, "caption", None)

        file_name_suffix = ".unknown"
        if not file_name:
            file_name_suffix = get_extension(
                media_obj.file_id, getattr(media_obj, "mime_type", "")
            )
        else:
            # file_name = file_name.split(".")[0]
            _, file_name_without_suffix = os.path.split(os.path.normpath(file_name))
            file_name, file_name_suffix = os.path.splitext(file_name_without_suffix)
            if not file_name_suffix:
                file_name_suffix = get_extension(
                    media_obj.file_id, getattr(media_obj, "mime_type", "")
                )

        if caption:
            caption = validate_title(caption)
            app.set_caption_name(chat_id, message.media_group_id, caption)
            app.set_caption_entities(
                chat_id, message.media_group_id, message.caption_entities
            )
        else:
            caption = app.get_caption_name(chat_id, message.media_group_id)

        if not file_name and message.photo:
            file_name = f"{message.photo.file_unique_id}"

        gen_file_name = (
            app.get_file_name(message.id, file_name, caption) + file_name_suffix
        )

        file_save_path = app.get_file_save_path(_type, dirname, datetime_dir_name)

        temp_file_name = os.path.join(app.temp_save_path, dirname, gen_file_name)

        file_name = os.path.join(file_save_path, gen_file_name)
    return truncate_filename(file_name), truncate_filename(temp_file_name), file_format


def _mark_package_downloaded(chat_id, message_id: int) -> None:
    """Mark package items for a message as downloaded."""
    try:
        database = get_database()
    except DatabaseError:
        return
    try:
        with database.session() as session:
            mark_package_items_downloaded(
                session,
                app.resolve_storage_chat_id(chat_id),
                int(message_id),
            )
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning(f"标记资源包条目已下载失败: {exc}")


async def add_download_task(
    message: pyrogram.types.Message,
    node: TaskNode,
    enqueue: bool = True,
):
    """Add Download task."""
    if message.empty:
        return False
    node.download_status[message.id] = DownloadStatus.Downloading
    if not _persist_message_job(node, message, status="pending"):
        _mark_package_downloaded(node.chat_id, message.id)
        return False
    if enqueue:
        _direct_queued_keys.add(_message_job_key(node, message.id))
        await queue.put((message, node))
    node.total_task += 1
    return True


async def enqueue_download_messages(chat_id: int, message_ids):
    """Fetch messages and add them to the durable pending queue (Web API)."""
    client = app.client
    if client is None:
        raise RuntimeError("telegram client not ready")
    ids = list(message_ids)
    queued = 0
    for index in range(0, len(ids), 200):
        batch = ids[index : index + 200]
        messages = await client.get_messages(chat_id=chat_id, message_ids=batch)
        if not isinstance(messages, list):
            messages = [messages]
        for message in messages:
            if message is None or getattr(message, "empty", False):
                continue
            _, file_unique_id = _extract_media_info(message)
            if (
                app.enable_global_dedup
                and file_unique_id
                and _fingerprint_exists(file_unique_id)
            ):
                _mark_package_downloaded(chat_id, message.id)
                continue
            node = TaskNode(chat_id=chat_id)
            node.client = client
            node.is_running = True
            if await add_download_task(message, node, enqueue=False):
                queued += 1
    return queued


async def save_msg_to_file(
    app, chat_id: Union[int, str], message: pyrogram.types.Message
):
    """Write message text into file"""
    dirname = _resolve_dirname(chat_id, message)
    datetime_dir_name = message.date.strftime(app.date_format) if message.date else "0"

    file_save_path = app.get_file_save_path("msg", dirname, datetime_dir_name)
    file_name = os.path.join(
        app.temp_save_path,
        file_save_path,
        f"{app.get_file_name(message.id, None, None)}.txt",
    )

    os.makedirs(os.path.dirname(file_name), exist_ok=True)

    if _is_exist(file_name):
        return DownloadStatus.SkipDownload, None

    with open(file_name, "w", encoding="utf-8") as f:
        f.write(message.text or "")

    return DownloadStatus.SuccessDownload, file_name


async def download_task(
    client: pyrogram.Client, message: pyrogram.types.Message, node: TaskNode
):
    """Download and Forward media"""

    download_status, file_name = await download_media(
        client, message, app.media_types, app.file_formats, node
    )

    if app.enable_download_txt and message.text and not message.media:
        download_status, file_name = await save_msg_to_file(app, node.chat_id, message)

    if not node.bot:
        app.set_download_id(node, message.id, download_status)

    node.download_status[message.id] = download_status
    set_download_result_status(
        node.chat_id, message.id, _task_status_from_download(download_status)
    )
    _record_download_result(node, message, download_status, file_name)

    file_size = 0
    if file_name:
        try:
            file_size = os.path.getsize(file_name)
        except OSError:
            file_size = 0

    try:
        await upload_telegram_chat(
            client,
            node.upload_user if node.upload_user else client,
            app,
            node,
            message,
            download_status,
            file_name,
        )
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning(f"Message[{message.id}] 后处理转发/上传异常: {exc}")

    # rclone upload
    if (
        not node.upload_telegram_chat_id
        and download_status is DownloadStatus.SuccessDownload
        and file_name
    ):
        ui_file_name = file_name
        if app.hide_file_name:
            ui_file_name = f"****{os.path.splitext(file_name)[-1]}"
        try:
            if await app.upload_file(
                file_name,
                update_cloud_upload_stat,
                (node, message.id, ui_file_name),
            ):
                node.upload_success_count += 1
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(f"Message[{message.id}] rclone 上传异常: {exc}")

    try:
        await report_bot_download_status(
            node.bot,
            node,
            download_status,
            file_size,
        )
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning(f"Message[{message.id}] 状态上报异常: {exc}")


# pylint: disable = R0915,R0914


@record_download_status
async def download_media(
    client: pyrogram.client.Client,
    message: pyrogram.types.Message,
    media_types: List[str],
    file_formats: dict,
    node: TaskNode,
):
    """
    Download media from Telegram.

    Each of the files to download are retried 3 times with a
    delay of 5 seconds each.

    Parameters
    ----------
    client: pyrogram.client.Client
        Client to interact with Telegram APIs.
    message: pyrogram.types.Message
        Message object retrieved from telegram.
    media_types: list
        List of strings of media types to be downloaded.
        Ex : `["audio", "photo"]`
        Supported formats:
            * audio
            * document
            * photo
            * video
            * voice
    file_formats: dict
        Dictionary containing the list of file_formats
        to be downloaded for `audio`, `document` & `video`
        media types.

    Returns
    -------
    int
        Current message id.
    """

    # pylint: disable = R0912

    file_name: str = ""
    ui_file_name: str = ""
    task_start_time: float = time.time()
    media_size = 0
    _media = None
    selected_media_type = None
    original_message_id = getattr(message, "id", None)
    _set_node_error(node, original_message_id, None)
    _set_node_skip_reason(node, original_message_id, None)
    try:
        message = await fetch_message(client, message)
    except Exception as e:
        _set_node_error(node, original_message_id, f"fetch failed: {e}")
        logger.error(
            f"Message[{original_message_id}]: "
            f"{_t('could not be downloaded due to following exception')}:\n[{e}].",
            exc_info=True,
        )
        return DownloadStatus.FailedDownload, None
    try:
        for _type in media_types:
            _media = getattr(message, _type, None)
            if _media is None:
                continue
            file_name, temp_file_name, file_format = await _get_media_meta(
                node.chat_id, message, _media, _type
            )
            media_size = getattr(_media, "file_size", 0)
            file_unique_id = getattr(_media, "file_unique_id", None)
            if app.enable_global_dedup and _fingerprint_exists(file_unique_id):
                _set_node_skip_reason(node, message.id, "dedup")
                logger.info(
                    f"id={message.id} file_unique_id={file_unique_id} "
                    f"{_t('already download,download skipped')}."
                )
                return DownloadStatus.SkipDownload, None

            ui_file_name = file_name
            if app.hide_file_name:
                ui_file_name = f"****{os.path.splitext(file_name)[-1]}"

            if _can_download(_type, file_formats, file_format, _media):
                if _is_exist(file_name):
                    file_size = os.path.getsize(file_name)
                    if file_size and (not media_size or file_size == media_size):
                        _set_node_skip_reason(node, message.id, "exists")
                        logger.info(
                            f"id={message.id} {ui_file_name} "
                            f"{_t('already download,download skipped')}.\n"
                        )

                        return DownloadStatus.SkipDownload, None
                    if media_size and file_size != media_size:
                        logger.warning(
                            f"id={message.id} {ui_file_name} size mismatch "
                            f"({file_size}/{media_size}), redownloading."
                        )
            else:
                _set_node_skip_reason(node, message.id, "format")
                return DownloadStatus.SkipDownload, None

            selected_media_type = _type
            break
    except Exception as e:
        _set_node_error(node, message.id, str(e))
        logger.error(
            f"Message[{message.id}]: "
            f"{_t('could not be downloaded due to following exception')}:\n[{e}].",
            exc_info=True,
        )
        return DownloadStatus.FailedDownload, None
    if _media is None:
        _set_node_skip_reason(node, message.id, "no_media")
        return DownloadStatus.SkipDownload, None

    message_id = message.id
    attempt = 0
    file_ref_retries = 0
    downgraded_restart = False
    while attempt < 3:
        attempt += 1
        retry_index = attempt - 1
        existing_before = _partial_size(temp_file_name)
        resumed_this_attempt = existing_before > 0
        disk_error = _check_disk_space(
            temp_file_name, file_name, media_size, existing_before
        )
        if disk_error:
            _set_node_error(node, message_id, disk_error)
            logger.error(f"Message[{message.id}]: {disk_error}")
            break
        try:
            if hasattr(client, "get_file"):
                part_path = await _stream_media_to_temp(
                    client,
                    _media,
                    message_id,
                    temp_file_name,
                    media_size,
                    ui_file_name,
                    task_start_time,
                    node,
                )
                if os.path.exists(temp_file_name):
                    os.remove(temp_file_name)
                os.replace(part_path, temp_file_name)
                temp_download_path = temp_file_name
            else:
                temp_download_path = await client.download_media(
                    message,
                    file_name=temp_file_name,
                    progress=update_download_status,
                    progress_args=(
                        message_id,
                        ui_file_name,
                        task_start_time,
                        node,
                        client,
                    ),
                )

            if temp_download_path and isinstance(temp_download_path, str):
                if node.is_stop_transmission:
                    raise _DownloadStoppedError()
                _check_download_finish(media_size, temp_download_path, ui_file_name)
                await asyncio.sleep(0.5)
                if node.is_stop_transmission:
                    raise _DownloadStoppedError()
                _move_to_download_path(temp_download_path, file_name)
                _set_node_error(node, message_id, None)
                return DownloadStatus.SuccessDownload, file_name
        except _FILE_REFERENCE_ERRORS:
            await asyncio.sleep(RETRY_TIME_OUT)
            try:
                message = await fetch_message(client, message)
                refreshed_media = (
                    getattr(message, selected_media_type, None)
                    if selected_media_type
                    else None
                )
            except Exception as fetch_err:
                _set_node_error(node, message_id, f"refetch failed: {fetch_err}")
                logger.error(
                    f"Message[{message.id}]: refetch failed: {fetch_err}",
                    exc_info=True,
                )
                break
            if refreshed_media is None:
                _set_node_error(
                    node,
                    message_id,
                    f"refetch failed: media missing ({selected_media_type})",
                )
                logger.error(
                    f"Message[{message.id}]: refetch failed: "
                    f"media missing ({selected_media_type})"
                )
                break
            _media = refreshed_media
            refreshed_size = int(getattr(_media, "file_size", 0) or 0)
            if refreshed_size:
                media_size = refreshed_size
            progressed = _partial_size(temp_file_name) > existing_before
            file_ref_retries = 0 if progressed else file_ref_retries + 1
            if file_ref_retries >= MAX_FILE_REF_RETRIES:
                _set_node_error(
                    node, message_id, "file reference expired after 3 retries"
                )
                # pylint: disable = C0301
                logger.error(
                    f"Message[{message.id}]: "
                    f"{_t('file reference expired for 3 retries, download skipped.')}"
                )
                break
            logger.warning(
                f"Message[{message.id}]: "
                f"{_t('file reference expired, refetching')}..."
            )
            attempt -= 1
        except _PartialMediaInvalidError as invalid_err:
            if resumed_this_attempt and not downgraded_restart:
                downgraded_restart = True
                part_path = _partial_path(temp_file_name)
                try:
                    if os.path.exists(part_path):
                        os.remove(part_path)
                    backup_path = temp_file_name + ".bak"
                    if os.path.exists(backup_path):
                        os.remove(backup_path)
                except OSError as remove_err:
                    logger.warning(
                        f"Message[{message.id}]: failed to remove partial file: "
                        f"{remove_err}"
                    )
                logger.warning(
                    f"Message[{message.id}] resumed partial file invalid "
                    f"({invalid_err}), restarting from scratch."
                )
                attempt -= 1
                continue
            _set_node_error(
                node, message_id, f"size verification failed: {invalid_err}"
            )
            logger.error(
                f"Message[{message.id}]: download size verification failed: "
                f"{invalid_err}",
                exc_info=True,
            )
            break
        except pyrogram.errors.exceptions.bad_request_400.BadRequest as bad_err:
            _set_node_error(node, message_id, f"BadRequest: {bad_err}")
            logger.error(
                f"Message[{message.id}]: BadRequest: {bad_err}",
                exc_info=True,
            )
            break
        except pyrogram.errors.exceptions.flood_420.FloodWait as wait_err:
            throttle.set_cooldown(wait_err.value)
            notify("flood_wait", f"Message[{message.id}] FloodWait {wait_err.value}s")
            node.flood_wait = True
            node.flood_wait_ids.add(message.id)
            _set_node_error(node, message_id, f"FloodWait {wait_err.value}s")
            logger.warning("Message[{}]: FlowWait {}", message.id, wait_err.value)
            break
        except (pyrogram.StopTransmission, _DownloadStoppedError):
            _set_node_error(node, message_id, "stopped by user")
            logger.info(f"Message[{message.id}]: download stopped before publication")
            break
        except OSError as os_err:
            _set_node_error(node, message_id, f"OSError: {os_err}")
            if _is_session_error(os_err) or retry_index >= 1:
                dc_id = _media_dc_id(_media)
                if await reset_media_session(client, dc_id):
                    logger.warning(
                        f"Message[{message.id}] 已重置媒体会话 dc_id={dc_id}"
                    )
            if _check_timeout(retry_index, message.id):
                logger.error(
                    f"Message[{message.id}]: OSError retry exhausted, download skipped."
                )
            else:
                backoff = min(RETRY_BACKOFF_BASE * (2**retry_index), 40)
                logger.warning(
                    f"Message[{message.id}] OSError: {os_err}, retry after {backoff}s"
                )
                await asyncio.sleep(backoff)
        except TypeError:
            # pylint: disable = C0301
            _set_node_error(node, message_id, "download timeout")
            if _check_timeout(retry_index, message.id):
                logger.error(
                    f"Message[{message.id}]: {_t('Timing out after 3 reties, download skipped.')}"
                )
            else:
                logger.warning(
                    f"{_t('Timeout Error occurred when downloading Message')}[{message.id}], "
                    f"{_t('retrying after')} {RETRY_TIME_OUT} {_t('seconds')}"
                )
                await asyncio.sleep(RETRY_TIME_OUT)
        except Exception as e:
            # pylint: disable = C0301
            _set_node_error(node, message_id, str(e))
            logger.error(
                f"Message[{message.id}]: "
                f"{_t('could not be downloaded due to following exception')}:\n[{e}].",
                exc_info=True,
            )
            break

    if _get_node_error(node, message_id) is None:
        _set_node_error(node, message_id, "download failed")
    return DownloadStatus.FailedDownload, None


def _load_config():
    """Load config"""
    app.load_config()


def _check_config() -> bool:
    """Check config"""
    print_meta(logger)
    try:
        _load_config()
        logger.add(
            os.path.join(app.log_file_path, "tdl.log"),
            rotation="10 MB",
            retention="10 days",
            level=app.log_level,
        )
        logger.add(
            os.path.join(app.log_file_path, "download.log"),
            rotation="10 MB",
            retention="10 days",
            level=app.log_level,
            filter=lambda record: "download" in record["message"].lower(),
        )
    except Exception as e:
        logger.exception(f"load config error: {e}")
        return False

    return True


async def worker(client: pyrogram.client.Client):
    """Work for download task"""
    global _processing_count  # pylint: disable=global-statement
    while app.is_running:
        item = None
        counted = False
        active_key = None
        try:
            item = await queue.get()
            _processing_count += 1
            counted = True
            message = item[0]
            node: TaskNode = item[1]

            if (
                throttle.is_cooling_down()
                or get_download_state() is DownloadState.StopDownload
            ):
                await queue.put(item)
                item = None
                await asyncio.sleep(0.5)
                continue

            task_key = _message_job_key(node, message.id)
            _direct_queued_keys.discard(task_key)
            register_active_job(task_key, node, message.id)
            active_key = task_key
            if not await _wait_if_message_job_paused(node, message.id):
                item = None
                continue
            _mark_message_job_running(node, message.id)

            if node.is_stop_transmission:
                node.download_status[message.id] = DownloadStatus.FailedDownload
                _set_node_error(node, message.id, "stopped by user")
                _finish_message_job(
                    node,
                    message.id,
                    DownloadStatus.FailedDownload,
                    error="stopped by user",
                    error_type="permanent",
                )
                item = None
                continue

            if node.client:
                await download_task(node.client, message, node)
            else:
                await download_task(client, message, node)
            flood_ids = getattr(node, "flood_wait_ids", None)
            if flood_ids:
                is_flood = message.id in flood_ids
                flood_ids.discard(message.id)
                if not flood_ids:
                    node.flood_wait = False
            else:
                is_flood = bool(getattr(node, "flood_wait", False))
                if is_flood:
                    node.flood_wait = False
            error = _get_node_error(node, message.id)
            if is_flood:
                _mark_message_job_pending(
                    node, message.id, error=error, error_type="transient"
                )
            else:
                status = node.download_status.get(
                    message.id, DownloadStatus.FailedDownload
                )
                if status is DownloadStatus.FailedDownload:
                    _handle_failed_download(node, message.id, error)
                else:
                    _finish_message_job(node, message.id, status, error=None)
            item = None
        except asyncio.CancelledError:
            if item is not None:
                message = item[0]
                node = item[1]
                try:
                    if message.id in node.paused_ids:
                        _mark_message_job_paused(node, message.id)
                    else:
                        _mark_message_job_pending(node, message.id, error="")
                        _direct_queued_keys.add(_message_job_key(node, message.id))
                        queue.put_nowait(item)
                    item = None
                except Exception as cancel_err:  # pylint: disable=broad-except
                    logger.warning(f"回收取消任务失败: {cancel_err}")
            raise
        except Exception as e:
            logger.exception(f"{e}")
            if item is not None:
                message = item[0]
                node = item[1]
                try:
                    node.download_status[message.id] = DownloadStatus.FailedDownload
                    _set_node_error(node, message.id, str(e))
                    _handle_failed_download(node, message.id, str(e))
                except Exception as finish_err:  # pylint: disable=broad-except
                    logger.warning(f"更新失败任务状态出错: {finish_err}")
                item = None
        finally:
            if active_key:
                unregister_active_job(active_key)
            if counted:
                _processing_count = max(0, _processing_count - 1)


async def download_chat_task(
    client: pyrogram.Client,
    chat_download_config: ChatDownloadConfig,
    node: TaskNode,
):
    """Download all task"""
    messages_iter = get_chat_history_v2(
        client,
        node.chat_id,
        limit=node.limit,
        max_id=node.end_offset_id,
        offset_id=chat_download_config.last_read_message_id,
        reverse=True,
    )

    chat_download_config.node = node

    if chat_download_config.ids_to_retry:
        logger.info(f"{_t('Downloading files failed during last run')}...")
        skipped_messages: list = await client.get_messages(  # type: ignore
            chat_id=node.chat_id, message_ids=chat_download_config.ids_to_retry
        )

        for message in skipped_messages:
            await add_download_task(message, node)

    async for message in messages_iter:  # type: ignore
        meta_data = MetaData()

        caption = message.caption
        if caption:
            caption = validate_title(caption)
            app.set_caption_name(node.chat_id, message.media_group_id, caption)
            app.set_caption_entities(
                node.chat_id, message.media_group_id, message.caption_entities
            )
        else:
            caption = app.get_caption_name(node.chat_id, message.media_group_id)
        set_meta_data(meta_data, message, caption)

        if app.need_skip_message(chat_download_config, message.id):
            continue

        if app.exec_filter(chat_download_config, meta_data):
            await add_download_task(message, node)
        else:
            node.download_status[message.id] = DownloadStatus.SkipDownload
            if message.media_group_id:
                await upload_telegram_chat(
                    client,
                    node.upload_user,
                    app,
                    node,
                    message,
                    DownloadStatus.SkipDownload,
                )

    chat_download_config.need_check = True
    chat_download_config.total_task = node.total_task
    node.is_running = True


async def download_all_chat(client: pyrogram.Client):
    """Download All chat"""
    for key, value in app.chat_download_config.items():
        value.node = TaskNode(chat_id=key)
        try:
            await download_chat_task(client, value, value.node)
        except Exception as e:
            logger.warning(f"Download {key} error: {e}")
        finally:
            value.need_check = True


async def run_until_all_task_finish():
    """Normal download"""
    while True:
        finish: bool = True
        for _, value in app.chat_download_config.items():
            if not value.need_check or value.total_task != value.finish_task:
                finish = False

        if (not app.bot_token and finish) or app.restart_program:
            break

        await asyncio.sleep(1)


def _exec_loop():
    """Exec loop"""

    app.loop.run_until_complete(run_until_all_task_finish())


async def start_server(client: pyrogram.Client):
    """
    Start the server using the provided client.
    """
    await client.start()


async def stop_server(client: pyrogram.Client):
    """
    Stop the server using the provided client.
    """
    await client.stop()


def main():
    """Main function of the downloader."""
    tasks = []
    pending_task = None
    try:
        init_database(app.mysql_config)
        _recover_tasks_on_startup()
        _restore_runtime_state()
    except DatabaseError as exc:
        logger.error(f"数据库不可用，启动中止：{exc}")
        raise SystemExit(1) from exc

    client = HookClient(
        "media_downloader",
        api_id=app.api_id,
        api_hash=app.api_hash,
        proxy=app.proxy,
        workdir=app.session_file_path,
        start_timeout=app.start_timeout,
        no_updates=False,
    )
    sigterm_installed = False
    try:
        app.pre_run()
        init_web(app)

        def _request_stop(signum=None, _frame=None):
            logger.info(f"收到信号 {signum}，准备优雅退出...")
            app.restart_program = True
            app.is_running = False

        if (
            os.name == "posix"
            and threading.current_thread() is threading.main_thread()
        ):
            try:
                app.loop.add_signal_handler(
                    signal.SIGTERM,
                    lambda: _request_stop(signal.SIGTERM, None),
                )
                sigterm_installed = True
            except (NotImplementedError, RuntimeError) as sig_err:
                logger.warning(f"安装 SIGTERM 处理失败: {sig_err}")

        set_max_concurrent_transmissions(client, app.max_concurrent_transmissions)

        app.loop.run_until_complete(start_server(client))
        me = getattr(client, "me", None) or app.loop.run_until_complete(
            client.get_me()
        )
        app.self_user_id = getattr(me, "id", None)
        app.load_state_from_database()
        app.client = client
        app.enqueue_download_messages = enqueue_download_messages
        logger.success(_t("Successfully started (Press Ctrl+C to stop)"))

        app.loop.create_task(download_all_chat(client))
        pending_task = app.loop.create_task(pending_queue_loop(client))
        for _ in range(app.max_download_task):
            task = app.loop.create_task(worker(client))
            tasks.append(task)

        def _adjust_workers(value: int):
            while len(tasks) < value:
                tasks.append(app.loop.create_task(worker(client)))
            while len(tasks) > value:
                extra = tasks.pop()
                extra.cancel()

        def _set_concurrency(value: int):
            try:
                app.loop.call_soon_threadsafe(_adjust_workers, value)
            except RuntimeError:
                _adjust_workers(value)

        app.set_concurrency = _set_concurrency

        if app.bot_token:
            app.loop.run_until_complete(
                start_download_bot(app, client, add_download_task, download_chat_task)
            )
        _exec_loop()
    except KeyboardInterrupt:
        logger.info(_t("KeyboardInterrupt"))
    except Exception as e:
        logger.exception("{}", e)
    finally:
        app.is_running = False
        if sigterm_installed:
            try:
                app.loop.remove_signal_handler(signal.SIGTERM)
            except Exception:  # pylint: disable=broad-except
                pass
        if app.bot_token:
            app.loop.run_until_complete(stop_download_bot())
        for task in tasks:
            task.cancel()
        if pending_task:
            pending_task.cancel()
        pending = [task for task in tasks if task is not None]
        if pending_task:
            pending.append(pending_task)
        if pending:
            try:
                app.loop.run_until_complete(
                    asyncio.wait_for(
                        asyncio.gather(*pending, return_exceptions=True),
                        timeout=10,
                    )
                )
            except Exception as stop_err:  # pylint: disable=broad-except
                logger.warning(f"等待后台任务退出异常: {stop_err}")
        app.loop.run_until_complete(stop_server(client))
        logger.info(_t("Stopped!"))
        # check_for_updates(app.proxy)
        logger.info(f"{_t('update config')}......")
        app.update_config()
        logger.success(
            f"{_t('Updated last read message_id to config file')},"
            f"{_t('total download')} {app.total_download_task}, "
            f"{_t('total upload file')} "
            f"{app.cloud_drive_config.total_upload_success_file_count}"
        )


if __name__ == "__main__":
    if _check_config():
        main()
