"""test throttle state and notification hub"""

import unittest
from unittest import mock

import module.notify as notify_module
from module.throttle import Throttle, throttle


class ThrottleTestCase(unittest.TestCase):
    def setUp(self):
        self.state = Throttle()

    def test_cooldown(self):
        with mock.patch("module.throttle.time.time", return_value=1000.0):
            self.state.set_cooldown(5)
            self.assertEqual(self.state.remaining_cooldown(), 5.0)
            self.assertTrue(self.state.is_cooling_down())
            self.assertTrue(self.state.snapshot()["cooling_down"])
        with mock.patch("module.throttle.time.time", return_value=1006.0):
            self.assertEqual(self.state.remaining_cooldown(), 0.0)
            self.assertFalse(self.state.is_cooling_down())

    def test_low_speed_detection(self):
        self.assertIsNone(self.state.record_speed(300 * 1024, now=0))
        self.assertIsNone(self.state.record_speed(100 * 1024, now=1))
        self.assertIsNone(self.state.record_speed(100 * 1024, now=100))
        self.assertEqual(self.state.record_speed(100 * 1024, now=121), "speed_limited")
        self.assertIsNone(self.state.record_speed(100 * 1024, now=122))
        self.assertEqual(
            self.state.record_speed(500 * 1024, now=123), "speed_recovered"
        )
        self.assertFalse(self.state.speed_limited)

    def test_global_throttle_reset(self):
        throttle.set_cooldown(1)
        self.assertTrue(throttle.is_cooling_down())
        throttle.reset()
        self.assertFalse(throttle.is_cooling_down())


class NotifyTestCase(unittest.TestCase):
    def setUp(self):
        notify_module.clear_callbacks()

    def tearDown(self):
        notify_module.clear_callbacks()

    def test_register_and_notify(self):
        events = []

        def callback(event, msg):
            events.append((event, msg))

        notify_module.register_callback(callback)
        notify_module.register_callback(callback)
        notify_module.notify("test", "hello")
        self.assertEqual(events, [("test", "hello")])

    def test_callback_exception_isolated(self):
        events = []

        def bad_callback(event, msg):
            raise RuntimeError("boom")

        notify_module.register_callback(bad_callback)
        notify_module.register_callback(lambda event, msg: events.append(event))
        notify_module.notify("test", "hello")
        self.assertEqual(events, ["test"])
