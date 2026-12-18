"""test task store helpers"""

import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from module.app import TaskNode, TaskType
from module.database import MysqlConfig, init_database, reset_database
from module.task_store import (
    claim_pending_message_jobs,
    next_task_key,
    payload_to_task_node,
    reset_interrupted_tasks,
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
