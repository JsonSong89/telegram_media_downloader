"""test bot caption helpers and event-driven listen_forward"""

import asyncio
import unittest
from types import SimpleNamespace
from unittest import mock

import module.bot as bot_module
from module.app import ChatDownloadConfig, TaskNode, TaskType


class CaptionHelperTestCase(unittest.TestCase):
    def test_compute_caption_span_ascii(self):
        start, end = bot_module.compute_caption_span("hello ad", "ad")
        self.assertEqual((start, end), (6, 8))

    def test_compute_caption_span_utf16_emoji(self):
        start, end = bot_module.compute_caption_span("hi 😀 ad", "😀")
        self.assertEqual(end - start, 2)
        self.assertGreaterEqual(start, 0)

    def test_select_caption_entities(self):
        entities = [
            SimpleNamespace(offset=0, length=5),
            SimpleNamespace(offset=5, length=3),
            SimpleNamespace(offset=10, length=2),
        ]
        selected = bot_module.select_caption_entities(entities, 4, 8)
        self.assertEqual([(e.offset, e.length) for e in selected], [(0, 5), (5, 3)])


class ListenForwardEventTestCase(unittest.TestCase):
    def setUp(self):
        bot_module._bot.listen_forward_chat.clear()  # pylint: disable=protected-access

    def tearDown(self):
        bot_module._bot.listen_forward_chat.clear()  # pylint: disable=protected-access

    def test_event_handler_processes_new_message(self):
        node = TaskNode(
            chat_id=123,
            task_type=TaskType.ListenForward,
            task_id="1220-1",
        )
        node.is_running = True
        node.last_forward_message_id = 10
        bot_module._bot.listen_forward_chat[123] = node  # pylint: disable=protected-access
        message = SimpleNamespace(
            id=11, chat=SimpleNamespace(id=123), media_group_id=None
        )
        with mock.patch.object(
            bot_module, "forward_normal_content", new=mock.AsyncMock()
        ) as forward_mock, mock.patch.object(
            bot_module, "report_bot_status", new=mock.AsyncMock()
        ) as report_mock:
            asyncio.run(bot_module.listen_forward_event_handler(None, message))
        self.assertEqual(node.last_forward_message_id, 11)
        forward_mock.assert_awaited_once()
        report_mock.assert_awaited_once()

    def test_event_handler_ignores_old_message(self):
        node = TaskNode(
            chat_id=123,
            task_type=TaskType.ListenForward,
            task_id="1220-2",
        )
        node.is_running = True
        node.last_forward_message_id = 10
        bot_module._bot.listen_forward_chat[123] = node  # pylint: disable=protected-access
        message = SimpleNamespace(id=9, chat=SimpleNamespace(id=123))
        with mock.patch.object(
            bot_module, "forward_normal_content", new=mock.AsyncMock()
        ) as forward_mock:
            asyncio.run(bot_module.listen_forward_event_handler(None, message))
        forward_mock.assert_not_awaited()
        self.assertEqual(node.last_forward_message_id, 10)


class DownloadFinishCheckTestCase(unittest.TestCase):
    def test_zero_media_size_accepted(self):
        from media_downloader import _check_download_finish  # pylint: disable=import-outside-toplevel

        with mock.patch("media_downloader.os.path.getsize", return_value=5):
            _check_download_finish(0, "/tmp/f.mp4", "f.mp4")

    def test_size_mismatch_backup(self):
        from media_downloader import _check_download_finish  # pylint: disable=import-outside-toplevel

        with mock.patch("media_downloader.os.path.getsize", return_value=5):
            with mock.patch("media_downloader.os.replace") as replace_mock:
                with self.assertRaises(Exception):
                    _check_download_finish(10, "/tmp/f.mp4", "f.mp4")
                replace_mock.assert_called_with("/tmp/f.mp4", "/tmp/f.mp4.bak")


class BotDownloadFilterTestCase(unittest.TestCase):
    def test_download_rule_combines_bot_channel_and_command_filters(self):
        download_bot = bot_module.DownloadBot()
        channel_rule = ChatDownloadConfig()
        channel_rule.download_filter = "file_size <= 50MB"
        download_bot.app = SimpleNamespace(
            bot_download_filter="file_size <= 100MB",
            chat_download_config={"@mychan": channel_rule},
        )
        source = SimpleNamespace(id=-100123, username="mychan")
        rule = download_bot.download_rule(
            source, None, "media_type == 'video'"
        )
        self.assertIn("file_size <= 100MB", rule.download_filter)
        self.assertIn("file_size <= 50MB", rule.download_filter)
        self.assertIn("media_type == 'video'", rule.download_filter)

    def test_can_stop_requires_allowed_user(self):
        bot_module._bot.is_running = True  # pylint: disable=protected-access
        bot_module._bot.allowed_user_ids = [42]  # pylint: disable=protected-access
        self.assertTrue(
            bot_module._can_stop(42, TaskType.Download)  # pylint: disable=protected-access
        )
        self.assertFalse(
            bot_module._can_stop(7, TaskType.Download)  # pylint: disable=protected-access
        )
