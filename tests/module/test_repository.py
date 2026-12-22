"""test repository helpers and runtime state persistence"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from module.app import Application, DownloadStatus
from module.database import MysqlConfig, init_database, reset_database
from module.models import ChatProgress, DownloadHistory, MediaFingerprint
from module.repository import (
    add_fingerprint,
    get_download_history,
    has_fingerprint,
    load_chat_progress,
    record_download_history,
    save_chat_progress,
)


class RepositoryTestCase(unittest.TestCase):
    def setUp(self):
        self._tmpdir = TemporaryDirectory()
        db_path = Path(self._tmpdir.name) / "repo.db"
        self.database = init_database(
            MysqlConfig(url=f"sqlite:///{db_path}", auto_migrate=True)
        )

    def tearDown(self):
        reset_database()
        self._tmpdir.cleanup()

    def test_chat_progress_roundtrip(self):
        with self.database.session() as session:
            save_chat_progress(session, 123, 10, [3, 1, 3])
            save_chat_progress(session, 456, 5, [])
        with self.database.session() as session:
            progress = load_chat_progress(session)
        self.assertEqual(
            progress,
            {
                123: {"last_read_message_id": 10, "ids_to_retry": [1, 3]},
                456: {"last_read_message_id": 5, "ids_to_retry": []},
            },
        )
        with self.database.session() as session:
            save_chat_progress(session, 123, 20, [2])
        with self.database.session() as session:
            row = session.get(ChatProgress, 123)
            self.assertEqual(row.last_read_message_id, 20)
            self.assertEqual(row.ids_to_retry, [2])

    def test_download_history_upsert_and_filter(self):
        with self.database.session() as session:
            record_download_history(
                session,
                chat_id=1,
                message_id=10,
                status="failed",
                file_name="a.mp4",
                media_type="video",
                file_size=100,
                file_unique_id="u10",
            )
        with self.database.session() as session:
            row = session.query(DownloadHistory).one()
            self.assertEqual(row.status, "failed")
        with self.database.session() as session:
            record_download_history(
                session,
                chat_id=1,
                message_id=10,
                status="success",
                file_name="a.mp4",
                local_path="/tmp/a.mp4",
            )
        with self.database.session() as session:
            row = session.query(DownloadHistory).one()
            self.assertEqual(row.status, "success")
            self.assertEqual(row.local_path, "/tmp/a.mp4")
            self.assertEqual(row.file_size, 100)
        # later skip/fail must not overwrite a success record
        with self.database.session() as session:
            record_download_history(session, chat_id=1, message_id=10, status="skipped")
        with self.database.session() as session:
            row = session.query(DownloadHistory).one()
            self.assertEqual(row.status, "success")
            self.assertEqual(len(get_download_history(session, chat_id=1)), 1)
            self.assertEqual(
                len(get_download_history(session, chat_id=1, status="success")), 1
            )
            self.assertEqual(len(get_download_history(session, status="failed")), 0)

    def test_fingerprint_idempotent(self):
        with self.database.session() as session:
            self.assertFalse(has_fingerprint(session, "uid-1"))
            add_fingerprint(
                session,
                file_unique_id="uid-1",
                chat_id=1,
                message_id=2,
                file_name="a.jpg",
            )
            add_fingerprint(session, file_unique_id="uid-1", sha256="abc")
        with self.database.session() as session:
            self.assertTrue(has_fingerprint(session, "uid-1"))
            row = session.query(MediaFingerprint).one()
            self.assertEqual(row.sha256, "abc")
            self.assertEqual(row.chat_id, 1)
            self.assertFalse(has_fingerprint(session, ""))

    def test_application_update_config_persists_to_database(self):
        config_path = Path(self._tmpdir.name) / "config.yaml"
        data_path = Path(self._tmpdir.name) / "data.yaml"
        app = Application(str(config_path), str(data_path))
        app.config = {
            "api_id": 1,
            "api_hash": "hash",
            "media_types": ["video"],
            "file_formats": {"video": ["all"]},
            "chat": [{"chat_id": 123, "last_read_message_id": 0}],
            "mysql": {
                "url": f"sqlite:///{Path(self._tmpdir.name) / 'app.db'}",
                "auto_migrate": True,
            },
        }
        app.assign_config(app.config)
        # init_database already points to repo.db; re-init for app.db
        init_database(app.mysql_config)
        app.chat_download_config[123].last_read_message_id = 42
        app.chat_download_config[123].ids_to_retry = [7]
        app.update_config(True)
        self.assertTrue(config_path.exists())
        self.assertFalse(data_path.exists())
        dumped = config_path.read_text(encoding="utf-8")
        self.assertNotIn("last_read_message_id", dumped)
        self.assertNotIn("ids_to_retry", dumped)
        from module.database import (
            get_database,  # pylint: disable=import-outside-toplevel
        )

        with get_database().session() as session:
            progress = load_chat_progress(session)
        self.assertEqual(
            progress[123], {"last_read_message_id": 42, "ids_to_retry": [7]}
        )
        # new Application loads config and picks up DB state
        app2 = Application(str(config_path), str(data_path))
        app2.config_file = str(config_path)
        app2.load_config()
        app2.load_state_from_database()
        self.assertEqual(app2.chat_download_config[123].last_read_message_id, 42)
        self.assertEqual(app2.chat_download_config[123].ids_to_retry, [7])
        # update_config with database initialized should not touch data.yaml
        app2.update_config(True)
        self.assertFalse(data_path.exists())

    def test_saved_messages_me_aliases_to_numeric_id(self):
        config_path = Path(self._tmpdir.name) / "me_config.yaml"
        data_path = Path(self._tmpdir.name) / "me_data.yaml"
        app = Application(str(config_path), str(data_path))
        app.self_user_id = 839674808
        self.assertEqual(app.resolve_storage_chat_id("me"), 839674808)
        self.assertEqual(app.resolve_storage_chat_id("123"), 123)
        self.assertEqual(app.resolve_storage_chat_id(-100123), -100123)
        app.config = {
            "api_id": 1,
            "api_hash": "hash",
            "media_types": ["video"],
            "file_formats": {"video": ["all"]},
            "chat": [{"chat_id": "me", "last_read_message_id": 0}],
            "mysql": {
                "url": f"sqlite:///{Path(self._tmpdir.name) / 'me.db'}",
                "auto_migrate": True,
            },
        }
        app.assign_config(app.config)
        init_database(app.mysql_config)
        app.chat_download_config["me"].last_read_message_id = 77
        app.chat_download_config["me"].ids_to_retry = [9]
        app.update_config(True)
        from module.database import (
            get_database,  # pylint: disable=import-outside-toplevel
        )

        with get_database().session() as session:
            progress = load_chat_progress(session)
        self.assertEqual(
            progress[839674808], {"last_read_message_id": 77, "ids_to_retry": [9]}
        )
        app2 = Application(str(config_path), str(data_path))
        app2.load_config()
        app2.self_user_id = 839674808
        app2.load_state_from_database()
        self.assertEqual(app2.chat_download_config["me"].last_read_message_id, 77)
        self.assertEqual(app2.chat_download_config["me"].ids_to_retry, [9])
