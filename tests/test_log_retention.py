"""RAM log budgets and confirmed Klipper lifecycle resets preserve useful history."""

import json
import unittest
from unittest import mock

import test_service
from message_controller import MessageController
from snapshot_codec import SnapshotEncoder


class LogRetentionTests(unittest.TestCase):
    def test_status_and_error_budgets_are_independent_and_chronological(self):
        messages = MessageController()
        for index in range(350):
            messages.event("Status", str(index))
        for index in range(80):
            messages.event("Printer error", str(index), fault=True)
        for index in range(350, 450):
            messages.event("Status", str(index))
        statuses = [item for item in messages.events if not item["fault"]]
        errors = [item for item in messages.events if item["fault"]]
        self.assertEqual([int(item["detail"]) for item in statuses], list(range(250, 450)))
        self.assertEqual([int(item["detail"]) for item in errors], list(range(30, 80)))
        self.assertEqual(len(messages.events), 250)
        self.assertEqual([item["id"] for item in messages.events],
                         sorted(item["id"] for item in messages.events))

    def test_unacknowledged_notices_have_the_same_bounded_budgets(self):
        messages = MessageController()
        for index in range(1000):
            messages.event("Printer error", str(index), fault=True)
        for index in range(500):
            messages.event("Notice", str(index), modal=True)
        self.assertEqual(sum(item["fault"] for item in messages.notices), 50)
        self.assertEqual(sum(not item["fault"] for item in messages.notices), 200)
        self.assertEqual(len(messages.model({}, True)["active"]), 250)
        messages.acknowledge_errors()
        self.assertEqual(len(messages.notices), 200)
        self.assertEqual(sum(item["fault"] for item in messages.events), 50)

    def test_clear_errors_preserves_status_and_advances_the_history_revision(self):
        messages = MessageController()
        status = messages.event("Print complete")
        messages.event("Printer error", "old failure", fault=True)
        revision = messages.history_id
        self.assertTrue(messages.clear_errors())
        self.assertEqual(messages.events, [status])
        self.assertEqual(messages.notices, [])
        self.assertGreater(messages.history_id, revision)
        revision = messages.history_id
        self.assertFalse(messages.clear_errors())
        self.assertEqual(messages.history_id, revision)


class RestartLogRetentionTests(unittest.TestCase):
    setUp = test_service.ServiceTests.setUp

    def seed(self):
        self.s.event("Print complete", "Keep this Status entry")
        self.s.event("Printer error", "old failure", fault=True)

    def faults(self):
        return [item["detail"] for item in self.s.events if item["fault"]]

    def assert_status_kept(self):
        self.assertTrue(any(item["detail"] == "Keep this Status entry" for item in self.s.events))

    def test_requested_restart_cycle_clears_errors_and_publishes_removal(self):
        self.seed()
        self.s.execute({"action": "restart", "confirm": True})
        with self.assertRaises(EOFError):
            self.s.stream_message({"method": "notify_klippy_disconnected"})
        encoder = SnapshotEncoder()
        encoder.encode(self.s.screen_snapshot(), revisions={"events": self.s.history_id})
        with self.assertRaises(EOFError):
            self.s.stream_message({"method": "notify_klippy_ready"})
        self.assertEqual(self.faults(), [])
        self.assert_status_kept()
        self.assertFalse(any(item.get("fault") for item in self.s.notices))
        patch = json.loads(encoder.encode(self.s.screen_snapshot(), revisions={"events": self.s.history_id}))
        self.assertIn("events", patch["set"])
        self.assertFalse(any(item["fault"] for item in patch["set"]["events"]))

    def test_fallback_startup_then_ready_clears_errors(self):
        self.seed()
        self.s.merge_status({"webhooks": {"state": "startup"}})
        self.assertEqual(self.faults(), ["old failure"])
        self.s.merge_status({"webhooks": {"state": "ready"}})
        self.assertEqual(self.faults(), [])
        self.assert_status_kept()

    def test_ordinary_stream_reconnect_preserves_errors(self):
        self.s.merge_status(test_service.status(), eventtime=100, full=True, new_epoch=True)
        self.seed()
        self.s.set_stream_connected(False)
        self.s.merge_status(test_service.status(), eventtime=101, full=True, new_epoch=True)
        self.assertEqual(self.faults(), ["old failure"])
        self.assert_status_kept()

    def test_confirmed_remote_clock_reset_with_ready_baseline_clears_errors(self):
        self.s.merge_status(test_service.status(), eventtime=100, full=True, new_epoch=True)
        self.seed()
        self.s.merge_status(test_service.status(), eventtime=1, full=True, new_epoch=True)
        self.assertEqual(self.faults(), [])
        self.assert_status_kept()

    def test_unconfirmed_restart_and_cached_ready_do_not_clear_errors(self):
        self.seed()
        cursor = self.s.last_alert
        self.s.execute({"action": "restart", "confirm": True})
        self.s.merge_status({"webhooks": {"state": "ready"}})
        self.assertEqual(self.faults(), ["old failure"])
        self.assertEqual(self.s.last_alert, cursor)

    def test_failed_restart_request_does_not_clear_errors(self):
        self.seed()
        cursor = self.s.last_alert
        self.mr.request.side_effect = RuntimeError("Request rejected")
        with self.assertRaisesRegex(RuntimeError, "Request rejected"):
            self.s.execute({"action": "restart", "confirm": True})
        self.s.merge_status({"webhooks": {"state": "ready"}})
        self.assertEqual(self.faults(), ["old failure"])
        self.assertEqual(self.s.last_alert, cursor)

    def test_failed_startup_preserves_prior_errors_and_the_new_failure(self):
        self.seed()
        self.s.execute({"action": "restart", "confirm": True})
        self.s.merge_status({"webhooks": {"state": "startup"}})
        self.s.merge_status({"webhooks": {"state": "error", "state_message": "Invalid configuration"}})
        self.assertEqual(self.faults(), ["old failure", "Invalid configuration"])
        self.assert_status_kept()

    def test_requested_disconnect_then_new_ready_baseline_clears_errors(self):
        self.seed()
        self.s.execute({"action": "restart", "confirm": True})
        with self.assertRaises(EOFError):
            self.s.stream_message({"method": "notify_klippy_disconnected"})
        self.assertEqual(self.faults(), ["old failure"])
        self.s.merge_status(test_service.status(), full=True, new_epoch=True)
        self.assertEqual(self.faults(), [])
        self.assert_status_kept()

    def test_old_cached_ready_after_disconnect_does_not_clear_errors(self):
        self.seed()
        with self.assertRaises(EOFError):
            self.s.stream_message({"method": "notify_klippy_disconnected"})
        self.s.merge_status({"webhooks": {"state": "ready"}})
        self.assertEqual(self.faults(), ["old failure"])

    def test_same_ready_klippy_connection_retry_preserves_errors(self):
        self.s.merge_status(test_service.status(), eventtime=100, full=True, new_epoch=True)
        self.seed()
        for method in ("notify_klippy_disconnected", "notify_klippy_ready"):
            with self.assertRaises(EOFError):
                self.s.stream_message({"method": method})
        self.s.merge_status(test_service.status(), eventtime=101, full=True, new_epoch=True)
        self.assertEqual(self.faults(), ["old failure"])
        self.assert_status_kept()

    def test_external_restart_clears_errors_when_startup_is_observed(self):
        self.seed()
        with self.assertRaises(EOFError):
            self.s.stream_message({"method": "notify_klippy_disconnected"})
        startup = test_service.status()
        startup["webhooks"] = {"state": "startup"}
        self.s.merge_status(startup, full=True, new_epoch=True)
        self.assertEqual(self.faults(), ["old failure"])
        with self.assertRaises(EOFError):
            self.s.stream_message({"method": "notify_klippy_ready"})
        self.assertEqual(self.faults(), [])
        self.assert_status_kept()

    def test_failed_request_with_a_connection_retry_does_not_clear_errors(self):
        self.seed()

        def rejected(*args, **kwargs):
            with self.assertRaises(EOFError):
                self.s.stream_message({"method": "notify_klippy_disconnected"})
            raise RuntimeError("Request rejected")

        self.mr.request.side_effect = rejected
        with self.assertRaisesRegex(RuntimeError, "Request rejected"):
            self.s.execute({"action": "restart", "confirm": True})
        with self.assertRaises(EOFError):
            self.s.stream_message({"method": "notify_klippy_ready"})
        self.assertEqual(self.faults(), ["old failure"])

    def test_timeout_with_a_connection_retry_does_not_clear_errors(self):
        self.seed()
        self.s.execute({"action": "restart", "confirm": True})
        with self.assertRaises(EOFError):
            self.s.stream_message({"method": "notify_klippy_disconnected"})
        with mock.patch("service.time.monotonic", return_value=self.s.klipper_restart_deadline):
            self.s.expire_klipper_restart()
        before = self.faults()
        with self.assertRaises(EOFError):
            self.s.stream_message({"method": "notify_klippy_ready"})
        self.assertEqual(self.faults(), before)
        self.assertIn("old failure", before)
