"""test pyrogram extension hooks"""

import unittest
from unittest import mock

from module.pyrogram_extension import HookClient, HookSession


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
