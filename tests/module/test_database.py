"""test database models and yaml migration"""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from sqlalchemy import inspect, select

from module.database import (
    Database,
    DatabaseConfigError,
    DatabaseUnavailableError,
    MysqlConfig,
    init_database,
    reset_database,
)
from module.migrate_data import migrate_yaml_state
from module.models import (
    ChatProgress,
    DownloadHistory,
    MediaFingerprint,
    Task,
)


class DatabaseConfigTestCase(unittest.TestCase):
    def test_from_config_with_env_override(self):
        config = {
            "mysql": {
                "host": "db.internal",
                "port": 3307,
                "user": "u1",
                "password": "p1",
                "database": "tdl",
                "auto_migrate": False,
            }
        }
        with mock.patch.dict(
            os.environ,
            {
                "TDL_MYSQL_HOST": "env-host",
                "TDL_MYSQL_PORT": "3308",
                "TDL_MYSQL_USER": "env-user",
                "TDL_MYSQL_PASSWORD": "env-pass",
                "TDL_MYSQL_DATABASE": "env-db",
                "TDL_MYSQL_AUTO_MIGRATE": "true",
            },
            clear=False,
        ):
            mysql = MysqlConfig.from_config(config)
        self.assertEqual(mysql.host, "env-host")
        self.assertEqual(mysql.port, 3308)
        self.assertEqual(mysql.user, "env-user")
        self.assertEqual(mysql.password, "env-pass")
        self.assertEqual(mysql.database, "env-db")
        self.assertTrue(mysql.auto_migrate)
        self.assertIn("mysql+pymysql", mysql.resolved_url())
        self.assertIn("charset=utf8mb4", mysql.resolved_url())

    def test_missing_mysql_config_raises(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(DatabaseConfigError):
                MysqlConfig.from_config({})

    def test_invalid_port_raises(self):
        with self.assertRaises(DatabaseConfigError):
            MysqlConfig.from_config({"mysql": {"port": "abc"}})

    def test_fail_fast_unavailable_database(self):
        mysql = MysqlConfig(url="sqlite:////nonexistent_dir_xyz/tdl.db")
        with self.assertRaises(DatabaseUnavailableError):
            init_database(mysql)
        reset_database()


class DatabaseModelsTestCase(unittest.TestCase):
    def test_alembic_upgrade_and_crud(self):
        with TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "tdl.db"
            mysql = MysqlConfig(url=f"sqlite:///{db_path}", auto_migrate=True)
            database = init_database(mysql)
            try:
                tables = set(inspect(database.engine).get_table_names())
                self.assertTrue(
                    {
                        "tasks",
                        "download_history",
                        "media_fingerprints",
                        "chat_progress",
                        "alembic_version",
                    }.issubset(tables)
                )

                with database.session() as session:
                    task = Task(
                        task_key="1220-1",
                        task_type="download",
                        chat_id=123,
                        status="pending",
                        payload={"chat_id": 123},
                    )
                    session.add(task)
                    session.flush()
                    history = DownloadHistory(
                        chat_id=123,
                        message_id=10,
                        file_unique_id="unique-10",
                        file_name="a.mp4",
                        media_type="video",
                        status="success",
                        task_id=task.id,
                    )
                    fingerprint = MediaFingerprint(
                        file_unique_id="unique-10",
                        chat_id=123,
                        message_id=10,
                        file_name="a.mp4",
                    )
                    progress = ChatProgress(
                        chat_id=123,
                        last_read_message_id=9,
                        ids_to_retry=[10],
                    )
                    session.add_all([history, fingerprint, progress])

                with database.session() as session:
                    loaded = session.scalars(select(Task)).one()
                    self.assertEqual(loaded.task_key, "1220-1")
                    self.assertEqual(loaded.payload["chat_id"], 123)
                    self.assertEqual(
                        session.scalars(select(DownloadHistory)).one().file_name,
                        "a.mp4",
                    )
                    self.assertEqual(
                        session.scalars(select(MediaFingerprint)).one().file_unique_id,
                        "unique-10",
                    )
                    progress = session.get(ChatProgress, 123)
                    self.assertEqual(progress.last_read_message_id, 9)
                    self.assertEqual(progress.ids_to_retry, [10])
            finally:
                reset_database()

    def test_yaml_migration_idempotent(self):
        with TemporaryDirectory() as tmpdir:
            database = Database(
                MysqlConfig(url=f"sqlite:///{tmpdir}/migrate.db", auto_migrate=False)
            )
            database.create_all()
            config_data = {
                "chat": [
                    {"chat_id": 123, "last_read_message_id": 50},
                    {"chat_id": 456, "last_read_message_id": 5},
                ]
            }
            data_data = {
                "chat": [
                    {"chat_id": 123, "ids_to_retry": [7, 8]},
                    {"chat_id": 456, "ids_to_retry": [1]},
                ]
            }

            with database.session() as session:
                stats = migrate_yaml_state(session, config_data, data_data)
            self.assertEqual(stats.created, 2)
            self.assertEqual(stats.updated, 0)
            self.assertEqual(stats.unchanged, 0)

            with database.session() as session:
                progress = session.get(ChatProgress, 123)
                self.assertEqual(progress.last_read_message_id, 50)
                self.assertEqual(progress.ids_to_retry, [7, 8])

            with database.session() as session:
                stats = migrate_yaml_state(session, config_data, data_data)
            self.assertEqual(stats.created, 0)
            self.assertEqual(stats.updated, 0)
            self.assertEqual(stats.unchanged, 2)

            with database.session() as session:
                stats = migrate_yaml_state(
                    session,
                    {"chat": [{"chat_id": 123, "last_read_message_id": 60}]},
                    {"chat": [{"chat_id": 123, "ids_to_retry": [8, 9]}]},
                )
            self.assertEqual(stats.updated, 1)
            with database.session() as session:
                progress = session.get(ChatProgress, 123)
                self.assertEqual(progress.last_read_message_id, 60)
                self.assertEqual(progress.ids_to_retry, [7, 8, 9])
            database.dispose()
