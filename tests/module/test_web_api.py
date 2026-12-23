"""test web JSON API and security basics"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import module.web as web_module
from module.app import Application
from module.database import MysqlConfig, init_database, reset_database
from module.models import DownloadHistory, MediaFingerprint, Task
from module.download_stat import (
    DownloadState,
    _download_result,
    set_download_result_status,
)
from module.throttle import throttle


class WebApiTestCase(unittest.TestCase):
    def setUp(self):
        self._tmpdir = TemporaryDirectory()
        db_path = Path(self._tmpdir.name) / "web.db"
        self.database = init_database(
            MysqlConfig(url=f"sqlite:///{db_path}", auto_migrate=True)
        )
        self.app = Application("", "")
        self.app.max_download_task = 5
        self.app.media_types = ["video"]
        self.app.file_formats = {"video": ["all"]}
        self.app.enable_global_dedup = True
        self.app.language = self.app.language
        self.app.set_concurrency = mock.MagicMock()
        web_module._app = self.app  # pylint: disable=protected-access
        web_module._flask_app.config["LOGIN_DISABLED"] = True
        web_module._flask_app.config["TESTING"] = True
        web_module._login_failures.clear()  # pylint: disable=protected-access
        self.client = web_module.get_flask_app().test_client()
        throttle.reset()
        _download_result.clear()  # pylint: disable=protected-access

    def tearDown(self):
        reset_database()
        web_module._app = None  # pylint: disable=protected-access
        self._tmpdir.cleanup()

    def test_status(self):
        resp = self.client.get("/api/status")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertIn("download_speed", data)
        self.assertIn("throttle", data)
        self.assertEqual(data["max_download_task"], 5)

    def test_tasks_and_history_and_fingerprint(self):
        with self.database.session() as session:
            session.add(
                Task(
                    task_key="1220-1",
                    task_type="download_message",
                    chat_id=123,
                    status="success",
                )
            )
            session.add(
                DownloadHistory(
                    chat_id=123,
                    message_id=1,
                    file_unique_id="uid-1",
                    file_name="a.mp4",
                    media_type="video",
                    status="success",
                )
            )
            session.add(
                MediaFingerprint(
                    file_unique_id="uid-1",
                    chat_id=123,
                    message_id=1,
                    file_name="a.mp4",
                )
            )
        resp = self.client.get("/api/tasks?status=success")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.get_json()["items"]), 1)
        item = resp.get_json()["items"][0]
        self.assertIn("retry_count", item)
        self.assertIn("next_retry_at", item)
        self.assertIn("error_type", item)
        resp = self.client.get("/api/history?status=success&chat_id=123")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["items"][0]["file_name"], "a.mp4")
        resp = self.client.delete("/api/fingerprints/uid-1")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()["deleted"])
        resp = self.client.delete("/api/fingerprints/uid-1")
        self.assertEqual(resp.status_code, 404)

    def test_retry_failed_tasks(self):
        with self.database.session() as session:
            session.add(
                Task(
                    task_key="msg:123:1",
                    task_type="download_message",
                    chat_id=123,
                    status="failed",
                    payload={"message_id": 1, "chat_id": 123},
                    error="timeout",
                )
            )
            session.add(
                Task(
                    task_key="msg:123:2",
                    task_type="download_message",
                    chat_id=123,
                    status="failed",
                    payload={"message_id": 2, "chat_id": 123},
                    error="timeout",
                )
            )
            session.add(
                Task(
                    task_key="1220-1",
                    task_type="forward",
                    chat_id=123,
                    status="failed",
                )
            )
        resp = self.client.get(
            "/api/tasks?status=failed&task_type=download_message"
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        items = body["items"]
        self.assertEqual(body["total"], 2)
        self.assertEqual({item["message_id"] for item in items}, {1, 2})
        resp = self.client.post("/api/tasks/retry-failed", json={})
        self.assertEqual(resp.status_code, 400)
        resp = self.client.post(
            "/api/tasks/retry-failed", json={"task_keys": ["msg:123:1"]}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["requeued"], 1)
        resp = self.client.post("/api/tasks/retry-failed", json={"all": True})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["requeued"], 1)
        with self.database.session() as session:
            rows = {
                row.task_key: row
                for row in session.query(Task).all()
            }
        self.assertEqual(rows["msg:123:1"].status, "pending")
        self.assertEqual(rows["msg:123:2"].status, "pending")
        self.assertIsNone(rows["msg:123:1"].error)
        self.assertEqual(rows["1220-1"].status, "failed")

    def test_retry_now_scheduled_tasks(self):
        from module.task_store import schedule_task_retry

        with self.database.session() as session:
            session.add(
                Task(
                    task_key="msg:123:3",
                    task_type="download_message",
                    chat_id=123,
                    status="pending",
                    payload={"message_id": 3, "chat_id": 123},
                )
            )
            session.flush()
            schedule_task_retry(session, "msg:123:3", 300, "OSError: timeout")
            session.add(
                Task(
                    task_key="msg:123:4",
                    task_type="download_message",
                    chat_id=123,
                    status="success",
                )
            )
        resp = self.client.post("/api/tasks/retry-now", json={})
        self.assertEqual(resp.status_code, 400)
        resp = self.client.post(
            "/api/tasks/retry-now", json={"task_keys": ["msg:123:3", "msg:123:4"]}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["requeued"], 1)
        with self.database.session() as session:
            row = session.query(Task).filter_by(task_key="msg:123:3").one()
            self.assertIsNone(row.next_retry_at)
            self.assertEqual(row.retry_count, 0)
            self.assertIsNone(row.error)
            self.assertIsNone(row.error_type)

    def test_task_pause_resume_detail_and_runtime_state(self):
        with self.database.session() as session:
            session.add(
                Task(
                    task_key="msg:123:7",
                    task_type="download_message",
                    chat_id=123,
                    status="running",
                    payload={"message_id": 7, "chat_id": 123},
                )
            )
            session.add(
                Task(
                    task_key="msg:123:8",
                    task_type="download_message",
                    chat_id=123,
                    status="pending",
                )
            )
        resp = self.client.post("/api/tasks/pause", json={})
        self.assertEqual(resp.status_code, 400)
        resp = self.client.post(
            "/api/tasks/pause", json={"task_keys": ["msg:123:7"]}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["paused"], 1)
        resp = self.client.get("/api/tasks/detail?task_key=msg:123:7")
        self.assertEqual(resp.status_code, 200)
        detail = resp.get_json()
        self.assertEqual(detail["status"], "paused")
        self.assertEqual(detail["payload"]["message_id"], 7)
        resp = self.client.post(
            "/api/tasks/resume", json={"task_keys": ["msg:123:7"]}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["resumed"], 1)
        with self.database.session() as session:
            row = session.query(Task).filter_by(task_key="msg:123:7").one()
            self.assertEqual(row.status, "pending")
        resp = self.client.post("/api/download-state", json={"state": "pause"})
        self.assertEqual(resp.status_code, 200)
        with self.database.session() as session:
            from module.repository import get_runtime_state

            self.assertEqual(
                get_runtime_state(session, "download_state"),
                DownloadState.StopDownload.name,
            )
        self.client.post("/api/download-state", json={"state": "continue"})

    def test_concurrency_update(self):
        self.app.config_file = ""
        resp = self.client.post("/api/concurrency", json={"value": 3})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["value"], 3)
        self.app.set_concurrency.assert_called_with(3)
        resp = self.client.post("/api/concurrency", json={"value": 99})
        self.assertEqual(resp.status_code, 400)
        resp = self.client.get("/api/concurrency")
        self.assertEqual(resp.get_json()["value"], 3)

    def test_cleanup_temp_files(self):
        import os
        import time

        with TemporaryDirectory() as tmpdir:
            old_temp = Path(tmpdir) / "old.temp"
            old_bak = Path(tmpdir) / "old.bak"
            fresh_temp = Path(tmpdir) / "fresh.temp"
            other = Path(tmpdir) / "keep.mp4"
            for path in (old_temp, old_bak, fresh_temp, other):
                path.write_bytes(b"12345")
            old_time = time.time() - 3 * 86400
            os.utime(old_temp, (old_time, old_time))
            os.utime(old_bak, (old_time, old_time))
            self.app.temp_save_path = tmpdir
            resp = self.client.post(
                "/api/maintenance/cleanup-temp", json={"max_age_days": 1}
            )
            self.assertEqual(resp.status_code, 200)
            data = resp.get_json()
            self.assertEqual(data["deleted"], 2)
            self.assertFalse(old_temp.exists())
            self.assertFalse(old_bak.exists())
            self.assertTrue(fresh_temp.exists())
            self.assertTrue(other.exists())
            resp = self.client.post(
                "/api/maintenance/cleanup-temp", json={"max_age_days": 0}
            )
            self.assertEqual(resp.status_code, 400)

    def test_config_sanitized(self):
        self.app.api_hash = "secret-hash"
        self.app.bot_token = "secret-token"
        resp = self.client.get("/api/config")
        data = resp.get_json()
        self.assertNotIn("api_hash", data)
        self.assertNotIn("bot_token", data)
        self.assertEqual(data["enable_global_dedup"], True)

    def test_cross_origin_write_rejected(self):
        resp = self.client.post(
            "/api/concurrency",
            json={"value": 2},
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(resp.status_code, 403)
        resp = self.client.post(
            "/api/concurrency",
            json={"value": 2},
            headers={"Origin": "http://localhost"},
        )
        self.assertEqual(resp.status_code, 200)
        resp = self.client.post(
            "/api/concurrency",
            json={"value": 2},
            headers={
                "Origin": "https://hm_tg_download.jsonsong.com",
                "Host": "hm_tg_download.jsonsong.com",
            },
        )
        self.assertEqual(resp.status_code, 200)

    def test_downloads_status_and_state(self):
        _download_result[123] = {
            1: {
                "down_byte": 50,
                "total_size": 100,
                "file_name": "a.mp4",
                "download_speed": 10,
                "status": "downloading",
                "task_id": "1220-1",
                "start_time": 1.0,
            }
        }
        set_download_result_status(123, 1, "failed")
        resp = self.client.get("/api/downloads")
        self.assertEqual(resp.status_code, 200)
        items = resp.get_json()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["status"], "failed")
        self.assertEqual(items[0]["progress"], 50.0)
        self.assertEqual(items[0]["download_speed"], 0)
        resp = self.client.post("/api/download-state", json={"state": "pause"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["state"], DownloadState.StopDownload.name)
        resp = self.client.post("/api/download-state", json={"state": "continue"})
        self.assertEqual(resp.get_json()["state"], DownloadState.Downloading.name)
        resp = self.client.post("/api/download-state", json={"state": "bad"})
        self.assertEqual(resp.status_code, 400)

    def test_login_rate_limit(self):
        web_module._flask_app.config["LOGIN_DISABLED"] = False  # pylint: disable=protected-access
        web_module.web_login_users = {"root": "sha256:" + "0" * 64}  # pylint: disable=protected-access
        encrypted = web_module.deAesCrypt.encrypt("bad").decode()
        for _ in range(5):
            resp = self.client.post("/login", data={"password": encrypted})
            self.assertEqual(resp.status_code, 200)
        resp = self.client.post("/login", data={"password": encrypted})
        self.assertEqual(resp.status_code, 429)
