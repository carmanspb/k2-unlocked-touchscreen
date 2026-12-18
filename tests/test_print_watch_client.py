"""Print Watch socket client behavior."""

import unittest
from unittest import mock

import test_service  # Adds backend to sys.path.
from print_watch_client import PrintWatchClient


class PrintWatchClientTests(unittest.TestCase):
    def setUp(self):
        self.client = PrintWatchClient()
        self.assertEqual(self.client.api.path, "/run/k2-unlocked/print-watch/control.sock")
        self.api = self.client.api = mock.Mock()

    def test_print_watch_uses_feature_api(self):
        self.api.call.side_effect = [
            {"feature": "bed_debris", "available": True, "enabled": False},
            {"feature": "bed_debris", "available": True, "enabled": True},
        ]
        self.assertFalse(self.client.state("bed_debris")["enabled"])
        self.assertTrue(self.client.set_enabled("bed_debris", True)["enabled"])
        self.assertEqual(self.api.call.call_args_list, [
            mock.call("print_watch.get", {"feature": "bed_debris"}, timeout=4),
            mock.call("print_watch.set", {"feature": "bed_debris", "enabled": True}, timeout=5),
        ])

    def test_only_reads_retry_a_socket_that_is_still_starting(self):
        state = {"feature": "failed_print", "available": False, "enabled": False}
        self.api.call.side_effect = [FileNotFoundError(), ConnectionRefusedError(), state]
        with mock.patch("print_watch_client.time.sleep") as sleep:
            self.assertEqual(self.client.state("failed_print"), state)
        self.assertEqual(sleep.call_count, 2)

        self.api.call.reset_mock()
        self.api.call.side_effect = TimeoutError()
        with self.assertRaisesRegex(RuntimeError, "Print Watch is unavailable"):
            self.client.set_enabled("failed_print", True)
        self.api.call.assert_called_once()
