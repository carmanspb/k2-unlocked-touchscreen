"""Confirmed error-log resets cannot be undone by Moonraker's retained store."""

import threading
import unittest
from unittest import mock

import test_service


class ErrorStoreRestartTests(unittest.TestCase):
    setUp = test_service.ServiceTests.setUp

    def old_stream_error(self):
        self.base = self.s.last_alert + 100
        with mock.patch("service.time.time", return_value=self.base + 10):
            self.s.stream_message({"method": "notify_gcode_response", "params": ["!! old failure"]})

    def requested_restart(self):
        self.s.execute({"action": "restart", "confirm": True})
        for method in ("notify_klippy_disconnected", "notify_klippy_ready"):
            with self.assertRaises(EOFError):
                self.s.stream_message({"method": method})

    def prepare_poll(self, rows):
        for name in ("refresh_catalogue", "restore_timer_preferences", "update_screen_idle",
                     "preload_files", "preload_print_preview", "refresh_network", "refresh_platform"):
            setattr(self.s, name, mock.Mock())
        self.s.network_refresh_due = mock.Mock(return_value=False)
        self.s.system.timelapse = mock.Mock(return_value={})
        self.s.settings_refresh_needed = False
        self.s.stream_connected = False
        self.mr.request.side_effect = lambda path, *args, **kwargs: (
            {"gcode_store": rows} if path == "/server/gcode_store?count=30" else {})

    def poll_once(self):
        with mock.patch("service.time.sleep", side_effect=StopIteration):
            with self.assertRaises(StopIteration):
                self.s.poll()
        self.mr.request.assert_any_call("/server/gcode_store?count=30")

    def faults(self):
        return [item["detail"] for item in self.s.events if item["fault"]]

    def test_poll_drops_pre_restart_store_errors_and_keeps_new_errors(self):
        self.old_stream_error()
        self.assertEqual(self.faults(), ["old failure"])
        with mock.patch("service.time.time", return_value=self.base + 20):
            self.requested_restart()
        self.assertEqual(self.faults(), [])
        self.prepare_poll([
            {"time": self.base + 10, "type": "response", "message": "!! old failure"},
            {"time": self.base + 21, "type": "response", "message": "!! new failure"},
        ])
        self.poll_once()
        self.assertEqual(self.faults(), ["new failure"])

    def test_confirmed_restart_advances_cutoff_even_with_empty_ram_history(self):
        self.old_stream_error()
        self.s.messages.clear_errors()
        with mock.patch("service.time.time", return_value=self.base + 20):
            self.requested_restart()
        self.prepare_poll([
            {"time": self.base + 10, "type": "response", "message": "!! old failure"},
        ])
        self.poll_once()
        self.assertEqual(self.faults(), [])
        self.assertEqual(self.s.last_alert, self.base + 20)

    def test_ambiguous_connection_retry_does_not_advance_cutoff(self):
        self.old_stream_error()
        before = self.s.last_alert
        with mock.patch("service.time.time", return_value=self.base + 20):
            for method in ("notify_klippy_disconnected", "notify_klippy_ready"):
                with self.assertRaises(EOFError):
                    self.s.stream_message({"method": method})
        self.assertEqual(self.s.last_alert, before)
        self.assertEqual(self.faults(), ["old failure"])

    def test_fallback_insertion_and_restart_clear_are_atomic(self):
        self.old_stream_error()
        self.prepare_poll([
            {"time": self.base + 10, "type": "response", "message": "!! old failure"},
        ])
        insertion, resume, probed, cleared = (threading.Event() for _ in range(4))
        delegate = self.s.lock
        blocked, errors = [], []

        class ProbeLock:
            def __enter__(inner):
                if threading.current_thread().name == "restart-clear" and not probed.is_set():
                    acquired = delegate.acquire(blocking=False)
                    blocked.append(not acquired)
                    probed.set()
                    if acquired:
                        return inner
                delegate.acquire()
                return inner

            def __exit__(inner, *args):
                delegate.release()

        self.s.lock = ProbeLock()
        original_event = self.s.event

        def paused_event(*args, **kwargs):
            if args[:2] == ("Printer error", "old failure"):
                insertion.set()
                if not resume.wait(3):
                    raise AssertionError("Timed out waiting to resume fallback insertion")
            return original_event(*args, **kwargs)

        def poll():
            try:
                self.poll_once()
            except BaseException as error:
                errors.append(error)

        def clear():
            try:
                self.requested_restart()
            except BaseException as error:
                errors.append(error)
            finally:
                cleared.set()

        reader = threading.Thread(target=poll, name="fallback-poll")
        restarter = threading.Thread(target=clear, name="restart-clear")
        with mock.patch.object(self.s, "event", side_effect=paused_event), \
             mock.patch("service.time.time", return_value=self.base + 20):
            reader.start()
            try:
                self.assertTrue(insertion.wait(3))
                restarter.start()
                self.assertTrue(probed.wait(3))
                # On the faulty implementation the clear can finish while the
                # old row is paused between its cursor comparison and insertion.
                if not blocked[0]:
                    self.assertTrue(cleared.wait(3))
            finally:
                resume.set()
                reader.join(3)
                if restarter.ident is not None:
                    restarter.join(3)
        self.assertFalse(reader.is_alive() or restarter.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(blocked, [True])
        self.assertEqual(self.faults(), [])
        self.assertEqual(self.s.last_alert, self.base + 20)
