"""test resource package scanner and package repository/web API"""

import asyncio
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

import module.web as web_module
from module.database import MysqlConfig, init_database, reset_database
from module.models import Package, PackageItem, ScanState
from module.repository import (
    count_package_items,
    get_package_items,
    list_keyword_rules,
    list_packages,
    match_keyword_rules,
    save_keyword_rule,
    upsert_package,
    upsert_package_item,
)
from module.scanner import extract_message_media, scan_chat_package


async def _fake_history(client, chat_id, **kwargs):
    yield SimpleNamespace(
        id=1,
        date=datetime(2026, 1, 2, 3, 4, 5),
        video=SimpleNamespace(
            file_name="a.mp4", file_size=100, file_unique_id="u1"
        ),
    )
    yield SimpleNamespace(id=2, text="no media")
    yield SimpleNamespace(
        id=3,
        date=datetime(2026, 2, 3, 4, 5, 6),
        photo=SimpleNamespace(
            file_name=None, file_size=50, file_unique_id="u2"
        ),
    )


class _FakeMessage:
    empty = False
    date = datetime(2026, 1, 2, 3, 4, 5)

    def __str__(self):
        return '{"id": 1, "date": "2026-01-02 03:04:05"}'


class ScannerTestCase(unittest.TestCase):
    def setUp(self):
        self._tmpdir = TemporaryDirectory()
        db_path = Path(self._tmpdir.name) / "scan.db"
        self.database = init_database(
            MysqlConfig(url=f"sqlite:///{db_path}", auto_migrate=True)
        )

    def tearDown(self):
        reset_database()
        self._tmpdir.cleanup()

    def test_extract_message_media(self):
        msg = SimpleNamespace(
            video=SimpleNamespace(file_name="a.mp4", file_size=10, file_unique_id="u")
        )
        self.assertEqual(extract_message_media(msg), ("video", "a.mp4", 10, "u"))
        self.assertIsNone(extract_message_media(SimpleNamespace()))

    def test_scan_chat_package_and_incremental(self):
        client = SimpleNamespace(get_chat=mock.AsyncMock(return_value=SimpleNamespace(title="频道A")))
        with mock.patch("module.scanner.get_chat_history_v2", new=_fake_history):
            result = asyncio.run(
                scan_chat_package(client, 123, limit=10, incremental=False)
            )
        self.assertEqual(result["scanned"], 3)
        self.assertEqual(result["indexed"], 2)
        self.assertEqual(result["last_scanned_message_id"], 3)
        with self.database.session() as session:
            packages = list_packages(session, chat_id=123)
            self.assertEqual(len(packages), 1)
            self.assertEqual(packages[0].title, "频道A")
            self.assertEqual(packages[0].total_items, 2)
            self.assertEqual(packages[0].total_size, 150)
            self.assertEqual(session.query(PackageItem).count(), 2)
            state = session.query(ScanState).one()
            self.assertEqual(state.last_scanned_message_id, 3)
            self.assertEqual(state.status, "idle")

    def test_scan_filters_id_and_date(self):
        client = SimpleNamespace(
            get_chat=mock.AsyncMock(return_value=SimpleNamespace(title="频道A"))
        )
        with mock.patch("module.scanner.get_chat_history_v2", new=_fake_history):
            result = asyncio.run(
                scan_chat_package(
                    client, 456, incremental=False, min_id=3, max_id=3
                )
            )
        self.assertEqual(result["scanned"], 1)
        self.assertEqual(result["indexed"], 1)
        self.assertEqual(result["last_scanned_message_id"], 3)
        with mock.patch("module.scanner.get_chat_history_v2", new=_fake_history):
            result = asyncio.run(
                scan_chat_package(
                    client,
                    457,
                    incremental=False,
                    start_date=datetime(2026, 2, 1),
                    end_date=datetime(2026, 2, 28, 23, 59, 59),
                )
            )
        self.assertEqual(result["scanned"], 1)
        self.assertEqual(result["indexed"], 1)

    def test_package_items_media_type_filters(self):
        with self.database.session() as session:
            pkg = upsert_package(session, chat_id=123, title="过滤包")
            session.flush()
            entries = [
                (1, "video", "movie.mp4"),
                (2, "photo", None),
                (3, "document", "pack.zip"),
                (4, "document", "readme.pdf"),
                (5, "audio", "song.mp3"),
                (6, "voice", "voice.ogg"),
                (7, "animation", "anim.gif"),
                (8, None, "mystery.bin"),
            ]
            for mid, media_type, file_name in entries:
                upsert_package_item(
                    session,
                    package_id=pkg.id,
                    chat_id=123,
                    message_id=mid,
                    media_type=media_type,
                    file_name=file_name,
                    file_size=10,
                    file_unique_id=f"u{mid}",
                )
            package_id = pkg.id
        with self.database.session() as session:
            def mids(**kwargs):
                rows = get_package_items(
                    session, package_id, order="asc", **kwargs
                )
                return [row.message_id for row in rows]

            self.assertEqual(mids(types=["video"]), [1])
            self.assertEqual(mids(types="image"), [2])
            self.assertEqual(mids(types=["archive"]), [3])
            self.assertEqual(mids(types=["document"]), [3, 4])
            self.assertEqual(mids(types=["audio"]), [5, 6])
            self.assertEqual(
                mids(exclude_types=["image", "archive"]),
                [1, 4, 5, 6, 7, 8],
            )
            self.assertEqual(
                mids(types=["document"], exclude_types=["archive"]), [4]
            )
            self.assertEqual(
                count_package_items(
                    session, package_id, exclude_types="image,archive"
                ),
                6,
            )

    def test_keyword_rules(self):
        with self.database.session() as session:
            save_keyword_rule(
                session,
                group_name="g1",
                required_keywords=["movie"],
                exclude_keywords=["bad"],
            )
            save_keyword_rule(
                session,
                group_name="g2",
                include_keywords=["anime", "film"],
                enabled=False,
            )
        with self.database.session() as session:
            rules = list_keyword_rules(session)
            self.assertEqual(len(rules), 2)
            self.assertTrue(match_keyword_rules("My Movie 2026", rules))
            self.assertFalse(match_keyword_rules("bad movie", rules))
            self.assertFalse(match_keyword_rules("anime film", rules))

    def test_package_edit_prune_delete_and_sort(self):
        client = SimpleNamespace(
            get_chat=mock.AsyncMock(return_value=SimpleNamespace(title="频道A"))
        )
        with mock.patch("module.scanner.get_chat_history_v2", new=_fake_history):
            asyncio.run(scan_chat_package(client, 123, incremental=False))
        app = SimpleNamespace()
        app.client = None
        app.loop = mock.MagicMock()
        web_module._app = app  # pylint: disable=protected-access
        web_module._flask_app.config["LOGIN_DISABLED"] = True  # pylint: disable=protected-access
        web_module._flask_app.config["TESTING"] = True  # pylint: disable=protected-access
        try:
            flask_client = web_module.get_flask_app().test_client()
            package_id = flask_client.get("/api/packages?chat_id=123").get_json()[
                "items"
            ][0]["id"]
            resp = flask_client.get(
                f"/api/packages/{package_id}/items?limit=1&order=asc"
            )
            page = resp.get_json()
            self.assertEqual(page["items"][0]["message_id"], 1)
            self.assertTrue(page["has_more"])
            self.assertEqual(page["next_cursor"], 1)
            resp = flask_client.get(
                f"/api/packages/{package_id}/items"
                f"?limit=1&order=asc&cursor={page['next_cursor']}"
            )
            page2 = resp.get_json()
            self.assertEqual(page2["items"][0]["message_id"], 3)
            self.assertFalse(page2["has_more"])
            resp = flask_client.get(
                f"/api/packages/{package_id}/items?order=desc"
            )
            self.assertEqual(resp.get_json()["items"][0]["message_id"], 3)
            resp = flask_client.patch(
                f"/api/packages/{package_id}",
                json={"title": "新标题", "package_type": "comment"},
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.get_json()["title"], "新标题")
            self.assertEqual(resp.get_json()["package_type"], "comment")
            resp = flask_client.post(
                f"/api/packages/{package_id}/prune", json={"min_id": 3}
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.get_json()["deleted_items"], 1)
            self.assertEqual(resp.get_json()["total_items"], 1)
            items = flask_client.get(
                f"/api/packages/{package_id}/items"
            ).get_json()["items"]
            self.assertEqual(len(items), 1)
            item_id = items[0]["id"]
            resp = flask_client.delete(
                f"/api/packages/{package_id}/items/{item_id}"
            )
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.get_json()["deleted"])
            resp = flask_client.post(
                f"/api/packages/{package_id}/prune", json={}
            )
            self.assertEqual(resp.status_code, 400)
            resp = flask_client.delete(f"/api/packages/{package_id}")
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.get_json()["deleted"])
            resp = flask_client.delete(f"/api/packages/{package_id}")
            self.assertEqual(resp.status_code, 404)
        finally:
            web_module._app = None  # pylint: disable=protected-access

    def test_web_packages_endpoint(self):
        client = SimpleNamespace(get_chat=mock.AsyncMock(return_value=SimpleNamespace(title="频道A")))
        with mock.patch("module.scanner.get_chat_history_v2", new=_fake_history):
            asyncio.run(scan_chat_package(client, 123, incremental=False))
        app = SimpleNamespace()
        app.client = object()
        app.loop = mock.MagicMock()
        web_module._app = app  # pylint: disable=protected-access
        web_module._flask_app.config["LOGIN_DISABLED"] = True  # pylint: disable=protected-access
        web_module._flask_app.config["TESTING"] = True  # pylint: disable=protected-access
        try:
            flask_client = web_module.get_flask_app().test_client()
            resp = flask_client.get("/api/packages?chat_id=123")
            self.assertEqual(resp.status_code, 200)
            items = resp.get_json()["items"]
            self.assertEqual(len(items), 1)
            package_id = items[0]["id"]
            resp = flask_client.get(f"/api/packages/{package_id}/items")
            payload = resp.get_json()
            items = payload["items"]
            self.assertEqual(len(items), 2)
            self.assertEqual(payload["total"], 2)
            self.assertEqual(items[0]["message_date"], "2026-01-02T03:04:05")
            resp = flask_client.get(
                f"/api/packages/{package_id}/items?limit=1&offset=1"
            )
            page = resp.get_json()
            self.assertEqual(page["total"], 2)
            self.assertEqual(len(page["items"]), 1)
            self.assertEqual(page["items"][0]["message_id"], 3)
            item_id = items[0]["id"]
            resp = flask_client.get(
                f"/api/packages/{package_id}/items?exclude_types=image"
            )
            filtered = resp.get_json()
            self.assertEqual(filtered["total"], 1)
            self.assertEqual(filtered["items"][0]["media_type"], "video")
            resp = flask_client.get(
                f"/api/packages/{package_id}/items?types=image"
            )
            filtered = resp.get_json()
            self.assertEqual(filtered["total"], 1)
            self.assertEqual(filtered["items"][0]["media_type"], "photo")
            def _run_detail(coro, timeout=10):
                coro.close()
                return _FakeMessage()

            with mock.patch("module.web._run_on_app_loop", side_effect=_run_detail):
                resp = flask_client.get(
                    f"/api/packages/{package_id}/items/{item_id}"
                )
            self.assertEqual(resp.status_code, 200)
            detail = resp.get_json()
            self.assertEqual(detail["telegram_message"]["id"], 1)
            def _run_one(coro, timeout=10):
                coro.close()
                return 1

            with mock.patch("module.web._run_on_app_loop", side_effect=_run_one):
                resp = flask_client.post(
                    f"/api/packages/{package_id}/items/{item_id}/download"
                )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.get_json()["queued"], 1)
            def _run_two(coro, timeout=10):
                coro.close()
                return 2

            with mock.patch("module.web._run_on_app_loop", side_effect=_run_two):
                resp = flask_client.post(
                    f"/api/packages/{package_id}/download", json={}
                )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.get_json()["queued"], 2)
            resp = flask_client.get(
                f"/api/packages/{package_id}/items/999999"
            )
            self.assertEqual(resp.status_code, 404)
            resp = flask_client.get("/api/scan-state?chat_id=123")
            self.assertEqual(resp.get_json()["state"]["last_scanned_message_id"], 3)
            resp = flask_client.post(
                "/api/keyword-rules", json={"group_name": "g", "include_keywords": ["a"]}
            )
            self.assertEqual(resp.status_code, 200)
            rule_id = resp.get_json()["id"]
            resp = flask_client.delete(f"/api/keyword-rules/{rule_id}")
            self.assertTrue(resp.get_json()["deleted"])
            with mock.patch("module.web._start_scan_task") as start_mock:
                resp = flask_client.post(
                    "/api/packages/scan",
                    json={
                        "chat_id": 123,
                        "limit": 10,
                        "min_id": 100,
                        "max_id": 200,
                        "start_date": "2026-01-01",
                        "end_date": "2026-01-31",
                    },
                )
                self.assertEqual(resp.status_code, 200)
                self.assertTrue(resp.get_json()["started"])
                kwargs = start_mock.call_args.kwargs
                self.assertEqual(kwargs["chat_id"], 123)
                self.assertEqual(kwargs["min_id"], 100)
                self.assertEqual(kwargs["max_id"], 200)
                self.assertEqual(kwargs["start_date"], datetime(2026, 1, 1))
                self.assertEqual(
                    kwargs["end_date"],
                    datetime(2026, 1, 31, 23, 59, 59, 999999),
                )
            resp = flask_client.post(
                "/api/packages/scan",
                json={"chat_id": 123, "start_date": "bad-date"},
            )
            self.assertEqual(resp.status_code, 400)
            resp = flask_client.post(
                "/api/packages/scan",
                json={"chat_id": 123, "min_id": 10, "max_id": 5},
            )
            self.assertEqual(resp.status_code, 400)
            resp = flask_client.post("/api/packages/scan", json={})
            self.assertEqual(resp.status_code, 400)
        finally:
            web_module._app = None  # pylint: disable=protected-access
