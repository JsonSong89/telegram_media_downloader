"""test task store helpers"""

import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from module.app import TaskNode, TaskType
from module.database import MysqlConfig, init_database, reset_database
from module.models import Task
from module.task_store import (
    claim_pending_message_jobs,
    get_task_retry_count,
    pause_message_jobs,
    requeue_failed_message_jobs,
    resume_message_jobs,
    reset_interrupted_tasks,
    retry_scheduled_message_jobs,
    schedule_task_retry,
    next_task_key,
    payload_to_task_node,
    task_node_to_payload,
    update_task_status,
    upsert_task,
)


class TaskStoreTestCase(unittest.TestCase):
    def setUp(self):
        self._tmpdir = TemporaryDirectory()
        db_path = Path(self._tmpdir.name) / "tasks.db"
        self.database = init_database(
            MysqlConfig(url=f"sqlite:///{db_path}", auto_migrate=True)
        )

    def tearDown(self):
        reset_database()
        self._tmpdir.cleanup()

    def test_next_task_key_daily_sequence(self):
        now = datetime(2026, 12, 20, 10, 0, 0)
        with self.database.session() as session:
            key1 = next_task_key(session, now)
            self.assertEqual(key1, "1220-1")
            upsert_task(
                session,
                task_key=key1,
                task_type="bot_task",
                chat_id=0,
                status="pending",
            )
        with self.database.session() as session:
            key2 = next_task_key(session, now)
            self.assertEqual(key2, "1220-2")
            self.assertEqual(next_task_key(session, datetime(2026, 12, 21)), "1221-1")

    def test_reset_and_claim_message_jobs(self):
        with self.database.session() as session:
            upsert_task(
                session,
                task_key="1220-1:10",
                task_type="download_message",
                chat_id=1,
                status="running",
                payload={"message_id": 10, "chat_id": 1},
            )
            upsert_task(
                session,
                task_key="1220-1:11",
                task_type="download_message",
                chat_id=1,
                status="pending",
                payload={"message_id": 11, "chat_id": 1},
            )
            upsert_task(
                session,
                task_key="1220-1",
                task_type="forward",
                chat_id=1,
                status="running",
            )
        with self.database.session() as session:
            stats = reset_interrupted_tasks(session)
        self.assertEqual(stats, {"requeued": 1, "interrupted": 1})
        with self.database.session() as session:
            jobs = claim_pending_message_jobs(session, limit=1)
            self.assertEqual(len(jobs), 1)
            self.assertEqual(jobs[0].task_key, "1220-1:10")
        with self.database.session() as session:
            # the other pending job remains for the next poll
            jobs = claim_pending_message_jobs(session, limit=10)
            self.assertEqual([job.task_key for job in jobs], ["1220-1:11"])

    def test_claim_pending_exclude_keys(self):
        with self.database.session() as session:
            upsert_task(
                session,
                task_key="msg:1:10",
                task_type="download_message",
                chat_id=1,
                status="pending",
                payload={"message_id": 10, "chat_id": 1},
            )
            upsert_task(
                session,
                task_key="msg:1:11",
                task_type="download_message",
                chat_id=1,
                status="pending",
                payload={"message_id": 11, "chat_id": 1},
            )
        with self.database.session() as session:
            jobs = claim_pending_message_jobs(
                session, limit=1, exclude_keys=["msg:1:10"]
            )
        self.assertEqual([job.task_key for job in jobs], ["msg:1:11"])

    def test_requeue_failed_message_jobs(self):
        with self.database.session() as session:
            upsert_task(
                session,
                task_key="msg:1:10",
                task_type="download_message",
                chat_id=1,
                status="failed",
                payload={"message_id": 10, "chat_id": 1},
                error="boom",
            )
            upsert_task(
                session,
                task_key="msg:1:11",
                task_type="download_message",
                chat_id=1,
                status="failed",
                payload={"message_id": 11, "chat_id": 1},
                error="boom2",
            )
            upsert_task(
                session,
                task_key="msg:1:12",
                task_type="download_message",
                chat_id=1,
                status="success",
            )
            upsert_task(
                session,
                task_key="1220-1",
                task_type="forward",
                chat_id=1,
                status="failed",
            )
        with self.database.session() as session:
            self.assertEqual(requeue_failed_message_jobs(session, []), [])
        with self.database.session() as session:
            keys = requeue_failed_message_jobs(session, ["msg:1:10"])
        self.assertEqual(keys, ["msg:1:10"])
        with self.database.session() as session:
            row = session.query(Task).filter_by(task_key="msg:1:10").one()
            self.assertEqual(row.status, "pending")
            self.assertIsNone(row.error)
            self.assertIsNone(row.finished_at)
            other = session.query(Task).filter_by(task_key="msg:1:11").one()
            self.assertEqual(other.status, "failed")
        with self.database.session() as session:
            keys = requeue_failed_message_jobs(session, None)
        self.assertEqual(keys, ["msg:1:11"])
        with self.database.session() as session:
            forward = session.query(Task).filter_by(task_key="1220-1").one()
            self.assertEqual(forward.status, "failed")
            success = session.query(Task).filter_by(task_key="msg:1:12").one()
            self.assertEqual(success.status, "success")


    def test_scheduled_retry_not_claimed_before_due(self):
        with self.database.session() as session:
            upsert_task(
                session,
                task_key="msg:1:20",
                task_type="download_message",
                chat_id=1,
                status="pending",
                payload={"message_id": 20, "chat_id": 1},
            )
            schedule_task_retry(session, "msg:1:20", 3600, "OSError: timeout")
        with self.database.session() as session:
            self.assertEqual(claim_pending_message_jobs(session, limit=10), [])
        with self.database.session() as session:
            row = session.query(Task).filter_by(task_key="msg:1:20").one()
            self.assertEqual(row.status, "pending")
            self.assertEqual(row.retry_count, 1)
            self.assertEqual(row.error_type, "transient")
            self.assertIsNotNone(row.next_retry_at)
        with self.database.session() as session:
            row = session.query(Task).filter_by(task_key="msg:1:20").one()
            row.next_retry_at = datetime(2020, 1, 1, 0, 0, 0)
        with self.database.session() as session:
            jobs = claim_pending_message_jobs(session, limit=10)
            self.assertEqual([job.task_key for job in jobs], ["msg:1:20"])
            self.assertEqual(jobs[0].status, "running")
            self.assertIsNone(jobs[0].next_retry_at)

    def test_requeue_and_retry_now_reset_retry_state(self):
        with self.database.session() as session:
            upsert_task(
                session,
                task_key="msg:1:21",
                task_type="download_message",
                chat_id=1,
                status="pending",
                payload={"message_id": 21, "chat_id": 1},
            )
            schedule_task_retry(session, "msg:1:21", 300, "OSError: timeout")
            failed_row = upsert_task(
                session,
                task_key="msg:1:22",
                task_type="download_message",
                chat_id=1,
                status="failed",
                error="boom",
                error_type="transient",
            )
            failed_row.retry_count = 5
        with self.database.session() as session:
            keys = retry_scheduled_message_jobs(session, ["msg:1:21"])
        self.assertEqual(keys, ["msg:1:21"])
        with self.database.session() as session:
            row = session.query(Task).filter_by(task_key="msg:1:21").one()
            self.assertEqual(row.retry_count, 0)
            self.assertIsNone(row.next_retry_at)
            self.assertIsNone(row.error)
            self.assertIsNone(row.error_type)
        with self.database.session() as session:
            keys = requeue_failed_message_jobs(session, ["msg:1:22"])
        self.assertEqual(keys, ["msg:1:22"])
        with self.database.session() as session:
            row = session.query(Task).filter_by(task_key="msg:1:22").one()
            self.assertEqual(row.status, "pending")
            self.assertEqual(row.retry_count, 0)
            self.assertIsNone(row.error_type)
            self.assertIsNone(row.next_retry_at)
            self.assertEqual(get_task_retry_count(session, "msg:1:22"), 0)

    def test_pause_and_resume_message_jobs(self):
        with self.database.session() as session:
            upsert_task(
                session,
                task_key="msg:1:31",
                task_type="download_message",
                chat_id=1,
                status="pending",
            )
            upsert_task(
                session,
                task_key="msg:1:32",
                task_type="download_message",
                chat_id=1,
                status="running",
            )
        with self.database.session() as session:
            paused = pause_message_jobs(session, ["msg:1:31"])
            self.assertEqual(paused, ["msg:1:31"])
        with self.database.session() as session:
            self.assertEqual(claim_pending_message_jobs(session, limit=10), [])
            row = session.query(Task).filter_by(task_key="msg:1:31").one()
            self.assertEqual(row.status, "paused")
        with self.database.session() as session:
            resumed = resume_message_jobs(
                session, ["msg:1:31"], active_keys=set()
            )
            self.assertEqual(resumed, ["msg:1:31"])
        with self.database.session() as session:
            row = session.query(Task).filter_by(task_key="msg:1:31").one()
            self.assertEqual(row.status, "pending")
        with self.database.session() as session:
            paused = pause_message_jobs(session, ["msg:1:32"])
            self.assertEqual(paused, ["msg:1:32"])
            resumed = resume_message_jobs(
                session, ["msg:1:32"], active_keys={"msg:1:32"}
            )
            self.assertEqual(resumed, ["msg:1:32"])
            row = session.query(Task).filter_by(task_key="msg:1:32").one()
            self.assertEqual(row.status, "running")

    def test_task_node_payload_roundtrip(self):
        node = TaskNode(
            chat_id=123,
            upload_telegram_chat_id=456,
            download_filter="media_type == video",
            limit=10,
            start_offset_id=1,
            end_offset_id=10,
            task_type=TaskType.Forward,
            task_id="1220-3",
            topic_id=7,
        )
        payload = task_node_to_payload(node)
        restored = payload_to_task_node(payload)
        self.assertEqual(restored.chat_id, 123)
        self.assertEqual(restored.upload_telegram_chat_id, 456)
        self.assertEqual(restored.download_filter, "media_type == video")
        self.assertEqual(restored.limit, 10)
        self.assertEqual(restored.start_offset_id, 1)
        self.assertEqual(restored.end_offset_id, 10)
        self.assertEqual(restored.task_type, TaskType.Forward)
        self.assertEqual(restored.task_id, "1220-3")
        self.assertEqual(restored.topic_id, 7)

    def test_update_task_status(self):
        with self.database.session() as session:
            upsert_task(
                session,
                task_key="1220-9:1",
                task_type="download_message",
                chat_id=1,
                status="running",
            )
        with self.database.session() as session:
            row = update_task_status(
                session, "1220-9:1", "success", progress_message_id=1
            )
            self.assertIsNotNone(row)
            self.assertEqual(row.status, "success")
            self.assertEqual(row.progress_message_id, 1)
            self.assertIsNotNone(row.finished_at)
            self.assertIsNone(update_task_status(session, "missing", "failed"))
