"""RFID success cues are driven by live authoritative completion only."""
import unittest
from unittest import mock

import test_service


class RfidSoundTests(unittest.TestCase):

    def setUp(self):
        test_service.ServiceTests.setUp(self)
        self.sound = mock.Mock()
        self.s.system.rfid_success_sound = self.sound
        worker = mock.patch("service.threading.Thread")
        self.thread = self.enterContext(worker)
        self.thread.side_effect = lambda *, target, daemon: mock.Mock(start=target)

    def update(self, record, *, message_id=None, time=100):
        status = {"external_rfid_reader": record}
        if message_id is not None:
            self.s.stream_message({"id": message_id, "result": {"status": status, "eventtime": time}})
        else:
            self.s.stream_message({"method": "notify_status_update", "params": [status, time]})

    def test_live_completion_only_and_deduplication(self):
        self.assertEqual(self.s.subscription_objects()["external_rfid_reader"],
                         ["applied_scan_id", "applied_scan_sequence"])
        self.update({"applied_scan_id": "instance", "applied_scan_sequence": 8}, message_id=1)
        self.sound.assert_not_called()
        self.update({"applied_scan_sequence": 9}, time=101)
        self.sound.assert_called_once_with()
        self.update({"applied_scan_sequence": 9}, time=102)
        self.update({"applied_scan_sequence": 8}, time=103)
        self.update({"applied_scan_id": "instance", "applied_scan_sequence": 9}, message_id=2, time=104)
        self.sound.assert_called_once_with()
        self.update({"applied_scan_sequence": 10}, time=105)
        self.assertEqual(self.sound.call_count, 2)

    def test_reconnect_and_new_instance_do_not_replay(self):
        self.update({"applied_scan_id": "old", "applied_scan_sequence": 3}, message_id=1)
        self.update({"applied_scan_sequence": 4})
        self.assertEqual(self.sound.call_count, 1)
        self.update({"applied_scan_id": "old", "applied_scan_sequence": 8}, message_id=1)
        self.update({"applied_scan_id": "new", "applied_scan_sequence": 1})
        self.assertEqual(self.sound.call_count, 1)
        self.update({"applied_scan_sequence": 2})
        self.assertEqual(self.sound.call_count, 2)

    def test_old_klipper_and_http_fallback_silent(self):
        self.update({}, message_id=1)
        self.s.merge_status({"external_rfid_reader": {
            "applied_scan_id": "instance", "applied_scan_sequence": 8}})
        self.update({"applied_scan_sequence": 9})
        self.update({"applied_scan_id": "instance", "applied_scan_sequence": 10}, message_id=1)
        self.sound.assert_not_called()

    def test_absent_old_system_api_fails_silently(self):
        from k2_system_adapter import K2SystemAdapter
        api = mock.Mock()
        api.call.side_effect = OSError("unavailable")
        K2SystemAdapter(api).rfid_success_sound()
        api.call.assert_called_once_with("sound.play", {"cue": "rfid_success"}, timeout=0.5)
