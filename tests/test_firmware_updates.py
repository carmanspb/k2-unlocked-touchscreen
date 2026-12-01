"""Keep firmware installation unavailable whenever printer state is unsafe."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_service import Service
import firmware_updates


class FirmwareUpdatesTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        config = self.root / "native-screen.cfg"
        config.write_text("[integration]\nprofile = unlocked\n")
        self.service = Service(config)
        self.service.connected = True
        self.service.publish_software({
            "automatic": True,
            "release": {"id": "release-1", "version": "1.5.0", "notes": "Do not push notes"},
        })

    def test_openklipper_rejects_updates_without_reading_firmware_inventory(self):
        config = self.root / "openklipper-screen.cfg"
        config.write_text("[integration]\nprofile = openklipper\n")
        with patch("firmware_updates.installed_components") as inventory:
            service = Service(config)
        inventory.assert_not_called()
        self.assertNotIn("software", service.snapshot())
        with self.assertRaisesRegex(ValueError, "require the K2 Unlocked touchscreen"):
            service.submit({"action": "update_check", "request_id": 1})

    def test_subscription_does_not_read_details(self):
        with patch("firmware_updates.read_object") as read:
            self.service.publish_software({"release": {"id": "release-2", "version": "1.6.0"}})
        read.assert_not_called()
        self.assertEqual(self.service.software_summary["release_id"], "release-2")
        self.assertNotIn("notes", self.service.software_summary)

    def test_details_require_matching_release(self):
        (self.root / "available.json").write_text(json.dumps({
            "release": {"id": "release-1", "version": "1.5.0", "notes": "Example notes"},
        }))
        with patch.object(firmware_updates, "RUNTIME", self.root):
            self.assertEqual(self.service.software_details("release-1")["notes"], "Example notes")
            with self.assertRaisesRegex(ValueError, "release changed"):
                self.service.software_details("release-2")

    def test_new_request_clears_retained_response_with_reused_id(self):
        self.service.software_response = {"request_id": 1, "notes": "Stale notes"}
        with patch("service.threading.Thread") as worker:
            self.service.submit({"action": "update_check", "request_id": 1})
        worker.return_value.start.assert_called_once_with()
        self.assertTrue(self.service.software_pending)
        self.assertEqual(self.service.software_response, {})

    def test_home_receives_details_only_after_request(self):
        self.service.visible_page = "home"
        self.assertEqual(self.service.snapshot()["software_response"], {})
        with patch.object(self.service, "software_details", return_value={
            "release_id": "release-1", "version": "1.5.0", "notes": "Example notes",
        }):
            self.service.run_software_action({
                "action": "update_details", "request_id": 1, "release_id": "release-1",
            })
        self.assertEqual(self.service.snapshot()["software_response"]["notes"], "Example notes")

    def test_install_requires_idle_and_explicit_confirmation(self):
        def install(state, confirmed=True):
            self.service.status = {
                "webhooks": {"state": "ready"}, "print_stats": {"state": state},
            }
            self.service.run_software_action({
                "action": "update_install", "request_id": 1,
                "release_id": "release-1", "confirmed": confirmed,
            })

        with patch("firmware_updates.command") as command:
            for state in ("printing", "paused", "", "error"):
                with self.subTest(state=state):
                    install(state)
                    self.assertIn("idle", self.service.software_response["error"])
            install("standby", confirmed=False)
            command.assert_not_called()
            install("standby")
            command.assert_called_once_with("install", release_id="release-1")

    def test_automatic_toggle_is_available_during_printing(self):
        self.service.status = {"print_stats": {"state": "printing"}}
        with patch("firmware_updates.command") as command:
            self.service.run_software_action({
                "action": "update_automatic", "request_id": 1, "enabled": False,
            })
        command.assert_called_once_with("set_automatic", enabled=False)
