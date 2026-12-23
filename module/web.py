"""web ui for media download"""

import asyncio
import hashlib
import hmac
import logging
import os
import secrets
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Optional
from urllib.parse import urlparse

import json

from flask import (
    Flask,
    Response,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    stream_with_context,
    url_for,
)
from flask_login import LoginManager, UserMixin, login_required, login_user
from sqlalchemy import func, select

import utils
from module.app import Application
from module.database import DatabaseError, get_database
from module.models import MediaFingerprint, Package, Task
from module.repository import (
    count_package_items,
    set_runtime_state,
    delete_keyword_rule,
    delete_package,
    get_download_history,
    get_package_item,
    get_package_items,
    get_scan_state,
    list_keyword_rules,
    list_packages,
    prune_package_items,
    refresh_package_totals,
    save_keyword_rule,
    update_package,
    update_package_item_dates,
)
from module.scanner import scan_chat_package
from module.task_control import (
    pause_active_jobs,
    resume_active_jobs,
)
from module.task_store import (
    pause_message_jobs,
    requeue_failed_message_jobs,
    resume_message_jobs,
    retry_scheduled_message_jobs,
)
from module.throttle import throttle
from module.download_stat import (
    DownloadState,
    get_download_result,
    get_download_state,
    get_total_download_speed,
    set_download_state,
)
from utils.crypto import AesBase64
from utils.format import format_byte

_log = logging.getLogger(__name__)
log = logging.getLogger("werkzeug")
log.setLevel(logging.ERROR)

_flask_app = Flask(__name__)

_flask_app.secret_key = os.environ.get("TDL_WEB_SECRET_KEY") or secrets.token_hex(32)
_flask_app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("TDL_WEB_COOKIE_SECURE", "").lower()
    in ("1", "true", "yes"),
)
_login_manager = LoginManager()
_login_manager.login_view = "login"
_login_manager.init_app(_flask_app)


@_login_manager.unauthorized_handler
def _unauthorized_handler():
    """Return JSON 401 for API calls, redirect to login for pages."""
    if request.path.startswith("/api/"):
        return jsonify({"error": "unauthorized"}), 401
    return redirect(url_for("login", next=request.path))
web_login_users: dict = {}
deAesCrypt = AesBase64("1234123412ABCDEF", "ABCDEF1234123412")
_app: Optional[Application] = None
_scan_futures: dict = {}
_date_backfill_in_progress: set = set()
_login_failures: dict = defaultdict(list)
_LOGIN_MAX_FAILURES = 5
_LOGIN_WINDOW_SECONDS = 300


def _password_matches(expected: str, supplied: str) -> bool:
    """Compare supplied password with plain or sha256-hashed config value."""
    if expected.startswith("sha256:"):
        digest = hashlib.sha256(supplied.encode("utf-8")).hexdigest()
        return hmac.compare_digest(expected[7:], digest)
    return hmac.compare_digest(expected, supplied)


def _check_same_origin() -> bool:
    """Reject cross-origin write requests when Origin/Referer is present."""
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return True
    source = request.headers.get("Origin") or request.headers.get("Referer")
    if not source:
        return True
    source_host = (urlparse(source).hostname or "").lower()
    if not source_host:
        return False
    # request.host is empty when the Host header contains characters Werkzeug
    # considers invalid (e.g. underscore in hm_tg_download.jsonsong.com), so
    # fall back to parsing the raw Host header.
    host_header = request.headers.get("Host") or request.host or ""
    request_host = (urlparse(f"//{host_header}").hostname or "").lower()
    return bool(request_host) and source_host == request_host


class User(UserMixin):
    """Web Login User"""

    def __init__(self):
        self.sid = "root"

    @property
    def id(self):
        """ID"""
        return self.sid


@_login_manager.user_loader
def load_user(_):
    """
    Load a user object from the user ID.

    Returns:
        User: The user object.
    """
    return User()


def get_flask_app() -> Flask:
    """get flask app instance"""
    return _flask_app


def run_web_server(app: Application):
    """
    Runs a web server using the Flask framework.
    """

    get_flask_app().run(
        app.web_host, app.web_port, debug=app.debug_web, use_reloader=False
    )


# pylint: disable = W0603
def init_web(app: Application):
    """
    Set the value of the users variable.

    Args:
        users: The list of users to set.

    Returns:
        None.
    """
    global web_login_users
    global _app
    _app = app
    if app.web_login_secret:
        web_login_users = {"root": app.web_login_secret}
    else:
        _flask_app.config["LOGIN_DISABLED"] = True
    if app.debug_web:
        threading.Thread(target=run_web_server, args=(app,)).start()
    else:
        threading.Thread(
            target=get_flask_app().run, daemon=True, args=(app.web_host, app.web_port)
        ).start()


@_flask_app.route("/login", methods=["GET", "POST"])
def login():
    """
    Function to handle the login route.

    Parameters:
    - No parameters

    Returns:
    - If the request method is "POST" and the username and
      password match the ones in the web_login_users dictionary,
      it returns a JSON response with a code of "1".
    - Otherwise, it returns a JSON response with a code of "0".
    - If the request method is not "POST", it returns the rendered "login.html" template.
    """
    if request.method == "POST":
        username = "root"
        client_ip = request.remote_addr or "unknown"
        now = time.time()
        _login_failures[client_ip] = [
            ts for ts in _login_failures[client_ip] if now - ts < _LOGIN_WINDOW_SECONDS
        ]
        if len(_login_failures[client_ip]) >= _LOGIN_MAX_FAILURES:
            return jsonify({"code": "0", "msg": "too many attempts"}), 429
        web_login_form = {}
        for key, value in request.form.items():
            if value:
                value = deAesCrypt.decrypt(value)
            web_login_form[key] = value

        if not web_login_form.get("password"):
            return jsonify({"code": "0"})

        password = web_login_form["password"]
        if username in web_login_users and _password_matches(
            web_login_users[username], password
        ):
            _login_failures.pop(client_ip, None)
            user = User()
            login_user(user)
            return jsonify({"code": "1"})

        _login_failures[client_ip].append(now)
        return jsonify({"code": "0"})

    return render_template("login.html")


def _serve_spa():
    """Serve built React SPA when available."""
    spa_dir = os.path.join(_flask_app.root_path, "static", "spa")
    index_file = os.path.join(spa_dir, "index.html")
    if not os.path.exists(index_file):
        return None
    return send_from_directory(spa_dir, "index.html")


@_flask_app.route("/")
@login_required
def index():
    """Index html"""
    spa = _serve_spa()
    if spa is not None:
        return spa
    return render_template(
        "index.html",
        download_state=(
            "pause" if get_download_state() is DownloadState.Downloading else "continue"
        ),
    )


@_flask_app.route("/get_download_status")
@login_required
def get_download_speed():
    """Get download speed"""
    return (
        '{ "download_speed" : "'
        + format_byte(get_total_download_speed())
        + '/s" , "upload_speed" : "0.00 B/s" } '
    )


@_flask_app.route("/set_download_state", methods=["POST"])
@login_required
def web_set_download_state():
    """Set download state"""
    state = request.args.get("state")

    if state == "continue" and get_download_state() is DownloadState.StopDownload:
        set_download_state(DownloadState.Downloading)
        return "pause"

    if state == "pause" and get_download_state() is DownloadState.Downloading:
        set_download_state(DownloadState.StopDownload)
        return "continue"

    return state


@_flask_app.route("/get_app_version")
def get_app_version():
    """Get telegram_media_downloader version"""
    return utils.__version__


@_flask_app.route("/get_download_list")
@login_required
def get_download_list():
    """get download list"""
    if request.args.get("already_down") is None:
        return "[]"

    already_down = request.args.get("already_down") == "true"

    download_result = get_download_result()
    result = "["
    for chat_id, messages in download_result.items():
        for idx, value in messages.items():
            total_size = value.get("total_size") or 0
            is_already_down = value.get("status") == "success"
            if not is_already_down and total_size:
                is_already_down = value["down_byte"] == total_size

            if already_down and not is_already_down:
                continue

            if result != "[":
                result += ","
            download_speed = format_byte(value["download_speed"]) + "/s"
            total_size = value.get("total_size") or 0
            down_byte = value.get("down_byte") or 0
            progress = round(down_byte / total_size * 100, 1) if total_size else 0
            status = value.get("status", "downloading")
            result += (
                '{ "chat":"'
                + f"{chat_id}"
                + '", "id":"'
                + f"{idx}"
                + '", "filename":"'
                + os.path.basename(value["file_name"])
                + '", "total_size":"'
                + f'{format_byte(total_size)}'
                + '" ,"download_progress":"'
            )
            result += (
                f'{progress}'
                + '" ,"download_speed":"'
                + download_speed
                + '" ,"status":"'
                + status
                + '" ,"save_path":"'
                + value["file_name"].replace("\\", "/")
                + '"}'
            )

    result += "]"
    return result


@_flask_app.before_request
def _enforce_same_origin():
    """Flask before_request hook for /api same-origin checks."""
    if request.path.startswith("/api/") and not _check_same_origin():
        return jsonify({"error": "cross-origin request rejected"}), 403
    return None


def _db_session():
    """Return a database session or None when DB unavailable."""
    try:
        database = get_database()
    except DatabaseError:
        return None
    return database.session()


@_flask_app.route("/api/status")
@login_required
def api_status():
    """Dashboard status."""
    task_counts = {}
    try:
        database = get_database()
        with database.session() as session:
            rows = session.execute(
                select(Task.status, func.count(Task.id)).group_by(Task.status)
            ).all()
            task_counts = dict(rows)
    except Exception:  # pylint: disable=broad-except
        task_counts = {}
    return jsonify(
        {
            "download_state": get_download_state().name,
            "download_speed": get_total_download_speed(),
            "download_speed_text": format_byte(get_total_download_speed()) + "/s",
            "throttle": throttle.snapshot(),
            "task_counts": task_counts,
            "max_download_task": _app.max_download_task if _app else None,
        }
    )


@_flask_app.route("/api/tasks")
@login_required
def api_tasks():
    """List persisted tasks."""
    status = request.args.get("status")
    task_type = request.args.get("task_type")
    chat_id = request.args.get("chat_id", type=int)
    limit = min(request.args.get("limit", default=50, type=int), 500)
    offset = request.args.get("offset", default=0, type=int)
    items = []
    total = 0
    try:
        database = get_database()
        with database.session() as session:
            filters = []
            if status:
                filters.append(Task.status == status)
            if task_type:
                filters.append(Task.task_type == task_type)
            if chat_id is not None:
                filters.append(Task.chat_id == chat_id)
            stmt = select(Task).where(*filters)
            total = (
                session.scalar(
                    select(func.count()).select_from(Task).where(*filters)
                )
                or 0
            )
            stmt = stmt.order_by(Task.created_at.desc()).limit(limit).offset(offset)
            items = [
                {
                    "id": row.id,
                    "task_key": row.task_key,
                    "task_type": row.task_type,
                    "chat_id": row.chat_id,
                    "status": row.status,
                    "message_id": _task_message_id(row),
                    "total_count": row.total_count,
                    "success_count": row.success_count,
                    "failed_count": row.failed_count,
                    "skipped_count": row.skipped_count,
                    "error": row.error,
                    "payload": row.payload,
                    "error_type": row.error_type,
                    "retry_count": row.retry_count,
                    "next_retry_at": row.next_retry_at.isoformat()
                    if row.next_retry_at
                    else None,
                    "created_at": row.created_at.isoformat()
                    if row.created_at
                    else None,
                    "updated_at": row.updated_at.isoformat()
                    if row.updated_at
                    else None,
                    "finished_at": row.finished_at.isoformat()
                    if row.finished_at
                    else None,
                }
                for row in session.scalars(stmt).all()
            ]
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"items": [], "total": 0, "error": str(exc)}), 503
    return jsonify({"items": items, "total": total})


@_flask_app.route("/api/tasks/retry-failed", methods=["POST"])
@login_required
def api_retry_failed_tasks():
    """Requeue selected or all failed message download tasks."""
    data = request.get_json(silent=True) or {}
    retry_all = bool(data.get("all", False))
    raw_keys = data.get("task_keys")
    if not retry_all:
        if not isinstance(raw_keys, list) or not raw_keys:
            return jsonify({"requeued": 0, "error": "task_keys is required"}), 400
        task_keys = [str(key) for key in raw_keys]
    else:
        task_keys = None
    try:
        database = get_database()
        with database.session() as session:
            requeued = requeue_failed_message_jobs(session, task_keys)
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"requeued": 0, "error": str(exc)}), 503
    return jsonify({"requeued": len(requeued), "task_keys": requeued})


@_flask_app.route("/api/tasks/retry-now", methods=["POST"])
@login_required
def api_retry_tasks_now():
    """Make scheduled pending message jobs immediately claimable."""
    data = request.get_json(silent=True) or {}
    retry_all = bool(data.get("all", False))
    raw_keys = data.get("task_keys")
    if not retry_all:
        if not isinstance(raw_keys, list) or not raw_keys:
            return jsonify({"requeued": 0, "error": "task_keys is required"}), 400
        task_keys = [str(key) for key in raw_keys]
    else:
        task_keys = None
    try:
        database = get_database()
        with database.session() as session:
            requeued = retry_scheduled_message_jobs(session, task_keys)
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"requeued": 0, "error": str(exc)}), 503
    return jsonify({"requeued": len(requeued), "task_keys": requeued})


@_flask_app.route("/api/tasks/detail")
@login_required
def api_task_detail():
    """Return one persisted task with payload for the details modal."""
    task_key = request.args.get("task_key")
    if not task_key:
        return jsonify({"error": "task_key is required"}), 400
    try:
        database = get_database()
        with database.session() as session:
            row = session.scalars(
                select(Task).where(Task.task_key == task_key)
            ).first()
            if row is None:
                return jsonify({"error": "task not found"}), 404
            return jsonify(
                {
                    "id": row.id,
                    "task_key": row.task_key,
                    "task_type": row.task_type,
                    "chat_id": row.chat_id,
                    "status": row.status,
                    "message_id": _task_message_id(row),
                    "total_count": row.total_count,
                    "success_count": row.success_count,
                    "failed_count": row.failed_count,
                    "skipped_count": row.skipped_count,
                    "error": row.error,
                    "payload": row.payload,
                    "error_type": row.error_type,
                    "retry_count": row.retry_count,
                    "next_retry_at": row.next_retry_at.isoformat()
                    if row.next_retry_at
                    else None,
                    "created_at": row.created_at.isoformat()
                    if row.created_at
                    else None,
                    "updated_at": row.updated_at.isoformat()
                    if row.updated_at
                    else None,
                    "finished_at": row.finished_at.isoformat()
                    if row.finished_at
                    else None,
                }
            )
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"error": str(exc)}), 503


@_flask_app.route("/api/tasks/pause", methods=["POST"])
@login_required
def api_pause_tasks():
    """Pause selected or all pending/running message jobs."""
    data = request.get_json(silent=True) or {}
    pause_all = bool(data.get("all", False))
    raw_keys = data.get("task_keys")
    if not pause_all:
        if not isinstance(raw_keys, list) or not raw_keys:
            return jsonify({"paused": 0, "error": "task_keys is required"}), 400
        task_keys = [str(key) for key in raw_keys]
    else:
        task_keys = None
    try:
        database = get_database()
        with database.session() as session:
            paused = pause_message_jobs(session, task_keys)
        pause_active_jobs(paused)
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"paused": 0, "error": str(exc)}), 503
    return jsonify({"paused": len(paused), "task_keys": paused})


@_flask_app.route("/api/tasks/resume", methods=["POST"])
@login_required
def api_resume_tasks():
    """Resume selected or all paused message jobs."""
    data = request.get_json(silent=True) or {}
    resume_all = bool(data.get("all", False))
    raw_keys = data.get("task_keys")
    if not resume_all:
        if not isinstance(raw_keys, list) or not raw_keys:
            return jsonify({"resumed": 0, "error": "task_keys is required"}), 400
        task_keys = [str(key) for key in raw_keys]
    else:
        task_keys = None
    try:
        database = get_database()
        with database.session() as session:
            stmt = select(Task.task_key).where(
                Task.task_type == "download_message",
                Task.status == "paused",
            )
            if task_keys is not None:
                if not task_keys:
                    return jsonify({"resumed": 0, "task_keys": []})
                stmt = stmt.where(Task.task_key.in_(task_keys))
            candidate_keys = [
                key for key in session.scalars(stmt).all() if key
            ]
        active = resume_active_jobs(candidate_keys)
        with database.session() as session:
            resumed = resume_message_jobs(
                session, candidate_keys, active_keys=active
            )
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"resumed": 0, "error": str(exc)}), 503
    return jsonify({"resumed": len(resumed), "task_keys": resumed})


@_flask_app.route("/api/history")
@login_required
def api_history():
    """List download history."""
    status = request.args.get("status")
    chat_id = request.args.get("chat_id", type=int)
    limit = min(request.args.get("limit", default=50, type=int), 500)
    items = []
    try:
        database = get_database()
        with database.session() as session:
            rows = get_download_history(
                session, chat_id=chat_id, status=status, limit=limit
            )
            items = [
                {
                    "id": row.id,
                    "chat_id": row.chat_id,
                    "message_id": row.message_id,
                    "file_unique_id": row.file_unique_id,
                    "file_name": row.file_name,
                    "media_type": row.media_type,
                    "file_size": row.file_size,
                    "status": row.status,
                    "error": row.error,
                    "task_id": row.task_id,
                    "local_path": row.local_path,
                    "created_at": row.created_at.isoformat()
                    if row.created_at
                    else None,
                    "finished_at": row.finished_at.isoformat()
                    if row.finished_at
                    else None,
                }
                for row in rows
            ]
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"items": [], "error": str(exc)}), 503
    return jsonify({"items": items})


@_flask_app.route("/api/fingerprints/<file_unique_id>", methods=["DELETE"])
@login_required
def api_delete_fingerprint(file_unique_id):
    """Remove a dedup fingerprint to allow re-download."""
    try:
        database = get_database()
        with database.session() as session:
            row = session.scalars(
                select(MediaFingerprint).where(
                    MediaFingerprint.file_unique_id == file_unique_id
                )
            ).first()
            if row is None:
                return jsonify({"deleted": False}), 404
            session.delete(row)
        return jsonify({"deleted": True})
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"deleted": False, "error": str(exc)}), 503


@_flask_app.route("/api/concurrency", methods=["GET", "POST"])
@login_required
def api_concurrency():
    """Read or adjust download concurrency (1-6)."""
    if request.method == "GET":
        return jsonify({"value": _app.max_download_task if _app else None})
    data = request.get_json(silent=True) or {}
    try:
        value = int(data.get("value"))
    except (TypeError, ValueError):
        return jsonify({"error": "invalid value"}), 400
    if not 1 <= value <= 6:
        return jsonify({"error": "value must be between 1 and 6"}), 400
    if _app is None:
        return jsonify({"error": "app not initialized"}), 503
    _app.max_download_task = value
    if callable(_app.set_concurrency):
        _app.set_concurrency(value)
    try:
        _app.config["max_download_task"] = value
        if getattr(_app, "config_file", ""):
            _app.update_config(immediate=True)
    except Exception as exc:  # pylint: disable=broad-except
        _log.warning("persist max_download_task failed: %s", exc)
    return jsonify({"value": value})


@_flask_app.route("/api/maintenance/cleanup-temp", methods=["POST"])
@login_required
def api_cleanup_temp():
    """Delete stale .temp/.bak files older than max_age_days."""
    data = request.get_json(silent=True) or {}
    try:
        max_age_days = float(data.get("max_age_days", 1))
    except (TypeError, ValueError):
        return jsonify({"deleted": 0, "error": "invalid max_age_days"}), 400
    if max_age_days < 0.1:
        return jsonify({"deleted": 0, "error": "max_age_days too small"}), 400
    temp_root = _app.temp_save_path if _app else None
    if not temp_root or not os.path.isdir(temp_root):
        return jsonify({"deleted": 0, "bytes": 0, "skipped": 0})
    cutoff = time.time() - max_age_days * 86400
    deleted = 0
    freed = 0
    skipped = 0
    for root, _, files in os.walk(temp_root):
        for name in files:
            if not (name.endswith(".temp") or name.endswith(".bak")):
                continue
            path = os.path.join(root, name)
            try:
                stat = os.stat(path)
                if stat.st_mtime >= cutoff:
                    skipped += 1
                    continue
                os.remove(path)
                deleted += 1
                freed += stat.st_size
            except OSError:
                continue
    return jsonify({"deleted": deleted, "bytes": freed, "skipped": skipped})


@_flask_app.route("/api/config")
@login_required
def api_config():
    """Expose sanitized runtime config (no credentials)."""
    if _app is None:
        return jsonify({"error": "app not initialized"}), 503
    return jsonify(
        {
            "language": _app.language.name,
            "save_path": _app.save_path,
            "media_types": list(_app.media_types),
            "file_formats": _app.file_formats,
            "max_download_task": _app.max_download_task,
            "max_concurrent_transmissions": _app.max_concurrent_transmissions,
            "enable_global_dedup": _app.enable_global_dedup,
            "start_timeout": _app.start_timeout,
            "web_host": _app.web_host,
            "web_port": _app.web_port,
        }
    )


@_flask_app.route("/api/events")
@login_required
def api_events():
    """Simple SSE stream for live status (speed/state/throttle)."""

    def _generate():
        while True:
            payload = {
                "download_state": get_download_state().name,
                "download_speed": get_total_download_speed(),
                "throttle": throttle.snapshot(),
            }
            yield f"data: {json.dumps(payload)}\n\n"
            time.sleep(2)

    return Response(
        stream_with_context(_generate()), mimetype="text/event-stream"
    )


@_flask_app.route("/app")
@login_required
def spa_index():
    """Serve built React SPA entry."""
    spa = _serve_spa()
    if spa is None:
        return jsonify({"error": "SPA not built; run cd web && npm run build"}), 404
    return spa


@_flask_app.route("/api/downloads")
@login_required
def api_downloads():
    """Return tracked download entries with live progress and status."""
    items = []
    for chat_id, messages in get_download_result().items():
        for message_id, value in messages.items():
            total_size = value.get("total_size") or 0
            down_byte = value.get("down_byte") or 0
            items.append(
                {
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "file_name": value.get("file_name"),
                    "total_size": total_size,
                    "down_byte": down_byte,
                    "progress": round(down_byte / total_size * 100, 1)
                    if total_size
                    else 0,
                    "download_speed": value.get("download_speed", 0),
                    "status": value.get("status", "downloading"),
                    "task_id": value.get("task_id"),
                    "start_time": value.get("start_time"),
                }
            )
    status_order = {"downloading": 0, "failed": 1, "skipped": 2, "success": 3}
    items.sort(
        key=lambda item: (
            status_order.get(item["status"], 9),
            item["start_time"] or 0,
        )
    )
    return jsonify({"items": items})


@_flask_app.route("/api/download-state", methods=["POST"])
@login_required
def api_download_state():
    """Pause or resume downloads."""
    data = request.get_json(silent=True) or {}
    state = data.get("state")
    if state == "pause":
        set_download_state(DownloadState.StopDownload)
    elif state == "continue":
        set_download_state(DownloadState.Downloading)
    else:
        return jsonify({"error": "state must be pause or continue"}), 400
    try:
        database = get_database()
        with database.session() as session:
            set_runtime_state(
                session, "download_state", get_download_state().name
            )
    except Exception as exc:  # pylint: disable=broad-except
        _log.warning("persist download state failed: %s", exc)
    return jsonify({"state": get_download_state().name})


@_flask_app.route("/api/packages")
@login_required
def api_packages():
    """List resource packages."""
    chat_id = request.args.get("chat_id", type=int)
    status = request.args.get("status")
    keyword = request.args.get("keyword")
    limit = min(request.args.get("limit", default=50, type=int), 500)
    offset = request.args.get("offset", default=0, type=int)
    try:
        database = get_database()
        with database.session() as session:
            rows = list_packages(
                session,
                chat_id=chat_id,
                status=status,
                keyword=keyword,
                limit=limit,
                offset=offset,
            )
            items = [
                {
                    "id": row.id,
                    "chat_id": row.chat_id,
                    "anchor_message_id": row.anchor_message_id,
                    "package_type": row.package_type,
                    "title": row.title,
                    "total_items": row.total_items,
                    "total_size": row.total_size,
                    "status": row.status,
                    "updated_at": row.updated_at.isoformat()
                    if row.updated_at
                    else None,
                }
                for row in rows
            ]
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"items": [], "error": str(exc)}), 503
    return jsonify({"items": items})


def _iso(value):
    """Serialize datetime to ISO string."""
    return value.isoformat() if value else None


def _task_message_id(row: Task) -> Optional[int]:
    """Extract message id from task payload or task_key."""
    if row.task_type != "download_message":
        return None
    payload = row.payload if isinstance(row.payload, dict) else {}
    message_id = payload.get("message_id")
    if message_id is not None:
        try:
            return int(message_id)
        except (TypeError, ValueError):
            pass
    key = row.task_key or ""
    _, _, tail = key.rpartition(":")
    if tail.isdigit():
        return int(tail)
    return None


def _serialize_package_item(row) -> dict:
    """Serialize a PackageItem row for API responses."""
    return {
        "id": row.id,
        "package_id": row.package_id,
        "chat_id": row.chat_id,
        "message_id": row.message_id,
        "file_unique_id": row.file_unique_id,
        "file_name": row.file_name,
        "media_type": row.media_type,
        "file_size": row.file_size,
        "downloaded": bool(row.downloaded),
        "message_date": _iso(row.message_date),
        "created_at": _iso(row.created_at),
    }


def _run_on_app_loop(coro, timeout: float = 10.0):
    """Run a coroutine on the application event loop from a Flask thread."""
    if _app is None:
        raise RuntimeError("app not initialized")
    if getattr(_app, "client", None) is None:
        raise RuntimeError("telegram client not ready")
    loop = getattr(_app, "loop", None)
    if not isinstance(loop, asyncio.AbstractEventLoop) or not loop.is_running():
        raise RuntimeError("app event loop not running")
    return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=timeout)


def _schedule_package_date_backfill(package_id: int) -> bool:
    """Schedule non-blocking background date backfill for all missing items."""
    if package_id in _date_backfill_in_progress:
        return True
    if _app is None or getattr(_app, "client", None) is None:
        return False
    loop = getattr(_app, "loop", None)
    if not isinstance(loop, asyncio.AbstractEventLoop) or not loop.is_running():
        return False
    try:
        database = get_database()
        with database.session() as session:
            rows = [
                row
                for row in get_package_items(session, package_id)
                if row.message_date is None
            ]
        if not rows:
            return False
        chat_id = rows[0].chat_id
        ids = [row.message_id for row in rows]

        async def _fetch_dates():
            client = _app.client
            for index in range(0, len(ids), 200):
                batch = ids[index : index + 200]
                try:
                    messages = await client.get_messages(
                        chat_id=chat_id, message_ids=batch
                    )
                except Exception as exc:  # pylint: disable=broad-except
                    _log.warning("回填资源包条目日期失败: %s", exc)
                    continue
                if not isinstance(messages, list):
                    messages = [messages]
                dates = {
                    message.id: getattr(message, "date", None)
                    for message in messages
                    if message is not None and getattr(message, "date", None)
                }
                if not dates:
                    continue
                with database.session() as session:
                    update_package_item_dates(session, package_id, dates)

        future = asyncio.run_coroutine_threadsafe(_fetch_dates(), loop)
        _date_backfill_in_progress.add(package_id)

        def _done(_):
            _date_backfill_in_progress.discard(package_id)

        future.add_done_callback(_done)
        return True
    except Exception:  # pylint: disable=broad-except
        return False


def _serialize_package(row) -> dict:
    """Serialize a Package row for API responses."""
    return {
        "id": row.id,
        "chat_id": row.chat_id,
        "anchor_message_id": row.anchor_message_id,
        "package_type": row.package_type,
        "title": row.title,
        "total_items": row.total_items,
        "total_size": row.total_size,
        "status": row.status,
        "updated_at": _iso(row.updated_at),
    }


@_flask_app.route("/api/packages/<int:package_id>/items")
@login_required
def api_package_items(package_id):
    """List items of a package with keyset pagination, sorting and filters."""
    limit = min(max(request.args.get("limit", default=100, type=int), 1), 500)
    order = request.args.get("order", "asc").lower()
    if order not in ("asc", "desc"):
        order = "asc"
    cursor_raw = request.args.get("cursor")
    cursor = None
    if cursor_raw not in (None, ""):
        try:
            cursor = int(cursor_raw)
        except ValueError:
            return jsonify({"error": "invalid cursor"}), 400
    offset = max(request.args.get("offset", default=0, type=int), 0)
    keyword = request.args.get("keyword") or None
    downloaded_raw = request.args.get("downloaded")
    downloaded = None
    if downloaded_raw is not None and downloaded_raw != "":
        downloaded = downloaded_raw.lower() in ("1", "true", "yes")
    types = request.args.get("types") or None
    exclude_types = request.args.get("exclude_types") or None

    try:
        database = get_database()
        with database.session() as session:
            rows = get_package_items(
                session,
                package_id,
                limit=limit + 1,
                offset=offset,
                keyword=keyword,
                downloaded=downloaded,
                order=order,
                cursor=cursor,
                types=types,
                exclude_types=exclude_types,
            )
            total = count_package_items(
                session,
                package_id,
                keyword=keyword,
                downloaded=downloaded,
                types=types,
                exclude_types=exclude_types,
            )
            items = [_serialize_package_item(row) for row in rows]
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"items": [], "total": 0, "error": str(exc)}), 503

    has_more = len(items) > limit
    items = items[:limit]
    next_cursor = items[-1]["message_id"] if has_more and items else None
    missing_ids = [
        item["message_id"] for item in items if item["message_date"] is None
    ]
    backfilling = False
    if missing_ids:
        backfilling = _schedule_package_date_backfill(package_id)
    return jsonify(
        {
            "items": items,
            "total": total,
            "limit": limit,
            "order": order,
            "has_more": has_more,
            "next_cursor": next_cursor,
            "backfilling": backfilling,
            "types": types,
            "exclude_types": exclude_types,
        }
    )


@_flask_app.route("/api/packages/<int:package_id>", methods=["PATCH", "DELETE"])
@login_required
def api_package_detail(package_id):
    """Edit or delete a resource package."""
    try:
        database = get_database()
        if request.method == "DELETE":
            with database.session() as session:
                deleted_items = delete_package(session, package_id)
            if deleted_items is None:
                return jsonify({"deleted": False, "error": "package not found"}), 404
            return jsonify({"deleted": True, "items_deleted": deleted_items})
        data = request.get_json(silent=True) or {}
        with database.session() as session:
            row = update_package(
                session,
                package_id,
                title=data.get("title"),
                package_type=data.get("package_type"),
            )
            if row is None:
                return jsonify({"error": "package not found"}), 404
            return jsonify(_serialize_package(row))
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"error": str(exc)}), 503


@_flask_app.route(
    "/api/packages/<int:package_id>/backfill-dates", methods=["POST"]
)
@login_required
def api_package_backfill_dates(package_id):
    """Schedule background backfill of missing message dates."""
    try:
        database = get_database()
        with database.session() as session:
            if session.get(Package, package_id) is None:
                return jsonify({"scheduled": False, "error": "package not found"}), 404
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"scheduled": False, "error": str(exc)}), 503
    scheduled = _schedule_package_date_backfill(package_id)
    return jsonify({"scheduled": scheduled})


@_flask_app.route("/api/packages/<int:package_id>/prune", methods=["POST"])
@login_required
def api_package_prune(package_id):
    """Delete old package items by message id, date or keep-last count."""
    data = request.get_json(silent=True) or {}
    try:
        min_id = (
            int(data.get("min_id"))
            if data.get("min_id") not in (None, "")
            else None
        )
        keep_last = (
            int(data.get("keep_last"))
            if data.get("keep_last") not in (None, "")
            else None
        )
        before_date = _parse_scan_date(data.get("before_date"))
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400
    if min_id is None and keep_last is None and before_date is None:
        return jsonify({"error": "provide min_id, keep_last or before_date"}), 400
    if keep_last is not None and keep_last <= 0:
        return jsonify({"error": "keep_last must be positive"}), 400
    try:
        database = get_database()
        with database.session() as session:
            package = session.get(Package, package_id)
            if package is None:
                return jsonify({"error": "package not found"}), 404
            deleted = prune_package_items(
                session,
                package_id,
                min_id=min_id,
                before_date=before_date,
                keep_last=keep_last,
            )
            session.flush()
            package = session.get(Package, package_id)
            return jsonify(
                {
                    "deleted_items": deleted,
                    "total_items": package.total_items if package else 0,
                    "total_size": package.total_size if package else 0,
                }
            )
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"error": str(exc)}), 503


@_flask_app.route(
    "/api/packages/<int:package_id>/items/<int:item_id>", methods=["DELETE"]
)
@login_required
def api_package_item_delete(package_id, item_id):
    """Delete one item from a package."""
    try:
        database = get_database()
        with database.session() as session:
            row = get_package_item(session, package_id, item_id)
            if row is None:
                return jsonify({"deleted": False, "error": "item not found"}), 404
            session.delete(row)
            session.flush()
            refresh_package_totals(session, package_id)
        return jsonify({"deleted": True})
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"deleted": False, "error": str(exc)}), 503


@_flask_app.route("/api/packages/<int:package_id>/items/<int:item_id>")
@login_required
def api_package_item_detail(package_id, item_id):
    """Return full stored info plus live Telegram message JSON for one item."""
    try:
        database = get_database()
        with database.session() as session:
            row = get_package_item(session, package_id, item_id)
            if row is None:
                return jsonify({"error": "item not found"}), 404
            data = _serialize_package_item(row)
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"error": str(exc)}), 503

    async def _fetch_message():
        return await _app.client.get_messages(
            chat_id=data["chat_id"], message_ids=data["message_id"]
        )

    try:
        message = _run_on_app_loop(_fetch_message(), timeout=10)
        if message is not None and not getattr(message, "empty", False):
            try:
                data["telegram_message"] = json.loads(str(message))
            except Exception:  # pylint: disable=broad-except
                data["telegram_message"] = str(message)
            message_date = getattr(message, "date", None)
            if message_date and not data["message_date"]:
                data["message_date"] = _iso(message_date)
    except Exception as exc:  # pylint: disable=broad-except
        data["telegram_error"] = str(exc)
    return jsonify(data)


async def _enqueue_package_items(chat_id: int, message_ids):
    """Enqueue package items via the downloader callback registered at startup."""
    callback = getattr(_app, "enqueue_download_messages", None)
    if callback is None:
        raise RuntimeError("download queue not ready")
    return await callback(chat_id, message_ids)


@_flask_app.route(
    "/api/packages/<int:package_id>/items/<int:item_id>/download",
    methods=["POST"],
)
@login_required
def api_package_item_download(package_id, item_id):
    """Add one package item to the download queue."""
    try:
        database = get_database()
        with database.session() as session:
            row = get_package_item(session, package_id, item_id)
            if row is None:
                return jsonify({"queued": 0, "error": "item not found"}), 404
            chat_id, message_id = row.chat_id, row.message_id
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"queued": 0, "error": str(exc)}), 503
    try:
        queued = _run_on_app_loop(
            _enqueue_package_items(chat_id, [message_id]), timeout=15
        )
    except RuntimeError as exc:
        return jsonify({"queued": 0, "error": str(exc)}), 503
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"queued": 0, "error": str(exc)}), 502
    return jsonify({"queued": queued, "chat_id": chat_id, "message_id": message_id})


@_flask_app.route("/api/packages/<int:package_id>/download", methods=["POST"])
@login_required
def api_package_download(package_id):
    """Add all pending items of a package to the download queue."""
    data = request.get_json(silent=True) or {}
    only_pending = bool(data.get("only_pending", True))
    try:
        database = get_database()
        with database.session() as session:
            package = session.get(Package, package_id)
            if package is None:
                return jsonify({"queued": 0, "error": "package not found"}), 404
            rows = get_package_items(session, package_id)
            items = [row for row in rows if not (only_pending and row.downloaded)]
            if not items:
                return jsonify({"queued": 0, "total": 0})
            groups: dict = {}
            for row in items:
                groups.setdefault(row.chat_id, []).append(row.message_id)
            total_items = len(items)
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"queued": 0, "error": str(exc)}), 503
    try:
        queued = 0
        for chat_id, message_ids in groups.items():
            queued += _run_on_app_loop(
                _enqueue_package_items(chat_id, message_ids), timeout=30
            )
    except RuntimeError as exc:
        return jsonify({"queued": 0, "error": str(exc)}), 503
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"queued": 0, "error": str(exc)}), 502
    return jsonify({"queued": queued, "total": total_items})


@_flask_app.route("/api/scan-state")
@login_required
def api_scan_state():
    """Get scan state for a chat."""
    chat_id = request.args.get("chat_id", type=int)
    if chat_id is None:
        return jsonify({"error": "chat_id required"}), 400
    try:
        database = get_database()
        with database.session() as session:
            state = get_scan_state(session, chat_id)
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"error": str(exc)}), 503
    return jsonify({"state": state})


@_flask_app.route("/api/keyword-rules", methods=["GET", "POST"])
@login_required
def api_keyword_rules():
    """List or create/update keyword rules."""
    try:
        database = get_database()
        if request.method == "GET":
            with database.session() as session:
                rules = [
                    {
                        "id": row.id,
                        "group_name": row.group_name,
                        "required_keywords": row.required_keywords or [],
                        "include_keywords": row.include_keywords or [],
                        "exclude_keywords": row.exclude_keywords or [],
                        "enabled": bool(row.enabled),
                    }
                    for row in list_keyword_rules(session)
                ]
            return jsonify({"items": rules})
        data = request.get_json(silent=True) or {}
        group_name = data.get("group_name")
        if not group_name:
            return jsonify({"error": "group_name required"}), 400
        with database.session() as session:
            row = save_keyword_rule(
                session,
                group_name=group_name,
                required_keywords=data.get("required_keywords"),
                include_keywords=data.get("include_keywords"),
                exclude_keywords=data.get("exclude_keywords"),
                enabled=bool(data.get("enabled", True)),
                rule_id=data.get("id"),
            )
            session.flush()
            rule_id = row.id
        return jsonify({"id": rule_id})
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"error": str(exc)}), 503


@_flask_app.route("/api/keyword-rules/<int:rule_id>", methods=["DELETE"])
@login_required
def api_delete_keyword_rule(rule_id):
    """Delete a keyword rule."""
    try:
        database = get_database()
        with database.session() as session:
            deleted = delete_keyword_rule(session, rule_id)
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"deleted": False, "error": str(exc)}), 503
    if not deleted:
        return jsonify({"deleted": False}), 404
    return jsonify({"deleted": True})


def _parse_scan_date(value, end_of_day: bool = False) -> Optional[datetime]:
    """Parse YYYY-MM-DD (or datetime string) into naive local datetime."""
    if not value:
        return None
    parsed: Optional[datetime] = None
    day_only = False
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                parsed = datetime.strptime(text, fmt)
                day_only = fmt == "%Y-%m-%d"
                break
            except ValueError:
                continue
    if parsed is None:
        raise ValueError("invalid date format, expected YYYY-MM-DD")
    if end_of_day and day_only:
        parsed = parsed + timedelta(days=1) - timedelta(microseconds=1)
    return parsed


def _parse_scan_params(data: dict) -> dict:
    """Parse and validate scan range parameters; raises ValueError."""
    try:
        limit = int(data.get("limit", 0) or 0)
        offset_id = int(data.get("offset_id", 0) or 0)
        anchor_message_id = int(data.get("anchor_message_id", 0) or 0)
        min_id = int(data.get("min_id", 0) or 0)
        max_id = int(data.get("max_id", 0) or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid numeric argument") from exc
    start_date = _parse_scan_date(data.get("start_date"))
    end_date = _parse_scan_date(data.get("end_date"), end_of_day=True)
    if min_id and max_id and min_id > max_id:
        raise ValueError("min_id must be <= max_id")
    if start_date and end_date and start_date > end_date:
        raise ValueError("start_date must be <= end_date")
    return {
        "limit": limit,
        "offset_id": offset_id,
        "anchor_message_id": anchor_message_id,
        "min_id": min_id,
        "max_id": max_id,
        "start_date": start_date,
        "end_date": end_date,
    }


def _start_scan_task(app: Application, **kwargs):
    """Schedule a package scan coroutine on the app event loop."""
    future = asyncio.run_coroutine_threadsafe(
        scan_chat_package(getattr(app, "client", None), **kwargs), app.loop
    )
    _scan_futures[kwargs["chat_id"]] = future

    def _cleanup(_):
        _scan_futures.pop(kwargs["chat_id"], None)

    future.add_done_callback(_cleanup)
    return future


@_flask_app.route("/api/packages/scan", methods=["POST"])
@login_required
def api_scan_package():
    """Trigger a background channel scan into resource packages."""
    if _app is None:
        return jsonify({"error": "app not initialized"}), 503
    data = request.get_json(silent=True) or {}
    try:
        chat_id = int(data.get("chat_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "chat_id required"}), 400
    if getattr(_app, "client", None) is None:
        return jsonify({"error": "telegram client not ready"}), 503
    existing = _scan_futures.get(chat_id)
    if existing is not None and not existing.done():
        return jsonify({"started": False, "error": "scan already running"}), 409
    try:
        params = _parse_scan_params(data)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        _start_scan_task(
            _app,
            chat_id=chat_id,
            title=data.get("title"),
            package_type=data.get("package_type", "channel"),
            incremental=bool(data.get("incremental", True)),
            **params,
        )
    except Exception as exc:  # pylint: disable=broad-except
        return jsonify({"started": False, "error": str(exc)}), 503
    return jsonify({"started": True, "chat_id": chat_id})
