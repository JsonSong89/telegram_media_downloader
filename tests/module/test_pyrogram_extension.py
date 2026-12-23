"""test pyrogram extension hooks"""

import asyncio
import unittest
from unittest import mock

from types import SimpleNamespace

from module.pyrogram_extension import (
    HookClient,
    HookSession,
    media_extension,
    reset_media_session,
)


class HookClientTestCase(unittest.TestCase):
    def test_start_timeout_default(self):
        client = HookClient(
            "test_default_timeout",
            api_id=1,
            api_hash="test",
            in_memory=True,
        )
        self.assertEqual(client.START_TIME_OUT, 60)

    def test_start_timeout_custom(self):
        client = HookClient(
            "test_custom_timeout",
            api_id=1,
            api_hash="test",
            in_memory=True,
            start_timeout=900,
        )
        self.assertEqual(client.START_TIME_OUT, 900)

    def test_hook_session_start_timeout(self):
        session = HookSession(
            mock.MagicMock(),
            2,
            "127.0.0.1",
            443,
            b"0" * 256,
            False,
            start_timeout=900,
        )
        self.assertEqual(session.START_TIMEOUT, 900)

    def test_reset_media_session_with_cooldown(self):
        class DummySession:
            def __init__(self):
                self.stopped = False

            async def stop(self):
                self.stopped = True

        class DummyClient:
            def __init__(self):
                self.media_sessions = {4: DummySession()}

        client = DummyClient()
        loop = asyncio.new_event_loop()
        try:
            first = loop.run_until_complete(reset_media_session(client, 4))
            self.assertTrue(first)
            self.assertNotIn(4, client.media_sessions)
            session = DummySession()
            client.media_sessions[4] = session
            second = loop.run_until_complete(reset_media_session(client, 4))
            self.assertFalse(second)
            self.assertFalse(session.stopped)
            self.assertIn(4, client.media_sessions)
        finally:
            loop.close()

    def test_media_extension_plain_text(self):
        media = SimpleNamespace(file_name="notes", mime_type="text/plain; charset=utf-8")
        self.assertEqual(media_extension(media), "txt")
        media2 = SimpleNamespace(file_name="readme.TXT", mime_type="text/plain")
        self.assertEqual(media_extension(media2), "txt")
