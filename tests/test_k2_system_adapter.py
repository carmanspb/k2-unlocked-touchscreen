"""K2 System request contract and messages shown by the touchscreen."""

import time
import unittest
from unittest import mock

import test_service  # Adds backend to sys.path.
from k2_system_adapter import K2SystemAdapter
from system_api import SystemAPIError


class K2SystemAdapterTests(unittest.TestCase):
    def setUp(self):
        self.api = mock.Mock()
        self.system = K2SystemAdapter(self.api)

    def test_system_operations_send_service_parameters(self):
        self.api.call.side_effect = [
            {"zone": "America/Detroit"},
            {"drive": {"id": "selected", "device": "/dev/sdb", "bytes": 1_000_000_000,
                       "mounted": True}},
            {"formatted": True}, {"ejected": True}, {"name": "klippy.log"},
            {"applied": True}, {"applied": True},
        ]
        self.assertEqual(self.system.set_timezone("America/Detroit"), "America/Detroit")
        self.assertEqual(self.system.usb_drive()["id"], "selected")
        self.system.format_usb("selected")
        self.system.eject_usb("selected")
        self.system.export_usb("selected", "logs", "klippy.log")
        self.system.set_backlight(percent=25)
        self.system.set_backlight(on=False)
        self.assertEqual(self.api.call.call_args_list, [
            mock.call("timezone.set", {"zone": "America/Detroit"}),
            mock.call("usb.get"),
            mock.call("usb.format", {"id": "selected", "confirm": True}, timeout=50),
            mock.call("usb.eject", {"id": "selected"}),
            mock.call("usb.export", {"id": "selected", "kind": "logs", "name": "klippy.log"}, timeout=50),
            mock.call("backlight.set", {"percent": 25}),
            mock.call("backlight.set", {"on": False}),
        ])

    def test_service_messages_are_preserved_for_all_error_codes(self):
        for code in ("mount_failed", "unsupported_filesystem", "ambiguous_volume",
                     "rollback_failed", "invalid_params", "future_service_error"):
            with self.subTest(code=code):
                message = "Reconnect the USB drive and try again."
                self.api.call.side_effect = SystemAPIError(message, code)
                with self.assertRaises(RuntimeError) as caught:
                    self.system.eject_usb("selected")
                self.assertEqual(str(caught.exception), message)

    def test_hardware_restart_uses_existing_service_control(self):
        self.system.restart_klipper_service("draft-token")
        self.api.call.assert_called_once_with(
            "service.set", {"id": "k2-klipper", "action": "restart",
                            "transaction": "draft-token"}, timeout=50
        )

    def test_hardware_patch_and_discard_share_transaction(self):
        self.system.patch_hardware("cartographer", "x_offset", -12.5, "draft-token")
        self.system.discard_hardware("draft-token")
        self.assertEqual(self.api.call.call_args_list, [
            mock.call("hardware.patch", {"id": "cartographer", "key": "x_offset",
                                         "value": -12.5, "transaction": "draft-token",
                                         "confirm": True}, timeout=20),
            mock.call("hardware.discard", {"transaction": "draft-token"}),
        ])

    def test_invalid_and_transport_errors_are_readable(self):
        self.api.call.side_effect = SystemAPIError("This time zone is unavailable.", "invalid_params")
        with self.assertRaisesRegex(RuntimeError, "This time zone is unavailable"):
            self.system.set_timezone("Missing/Zone")
        for error in (OSError("private socket path"), RuntimeError("invalid response")):
            self.api.call.side_effect = error
            with self.assertRaisesRegex(RuntimeError, "K2 System is unavailable"):
                self.system.usb_drive()


class TouchscreenSystemRoutingTests(unittest.TestCase):
    setUp = test_service.ServiceTests.setUp

    def test_usb_format_and_eject_use_selected_service_drive(self):
        drive = {"id": "selected", "mounted": True}
        self.s.system.usb_drive = mock.Mock(return_value=drive)
        self.s.system.format_usb = mock.Mock()
        self.s.execute({"action": "usb_format", "confirm": True})
        self.s.system.format_usb.assert_called_once_with("selected")
        self.assertTrue(self.s.platform["usb"]["mounted"])
        self.assertNotIn("ejected", self.s.platform["usb"])
        self.s.system.eject_usb = mock.Mock()
        self.s.execute({"action": "usb_eject"})
        self.s.system.eject_usb.assert_called_once_with("selected")
        self.assertFalse(self.s.platform["usb"]["mounted"])
        self.assertTrue(self.s.platform["usb"]["ejected"])

    def test_usb_query_failure_keeps_other_platform_refreshes_running(self):
        disk = {"id": "selected", "mounted": True}
        self.s.platform["usb"] = disk
        self.s.static_platform_at = time.monotonic()
        self.s.system.usb_drive = mock.Mock(side_effect=RuntimeError("K2 System unavailable"))
        with mock.patch("storage.free_space", return_value=123):
            self.s.refresh_platform()
        self.assertEqual(self.s.platform["usb"], disk)
        self.assertEqual(self.s.platform["free"], 123)

    def test_timezone_query_failure_keeps_static_refresh_running(self):
        self.s.static_platform["timezone"] = "America/Detroit"
        self.s.static_platform_at = float("-inf")
        self.s.system.timezone = mock.Mock(side_effect=RuntimeError("K2 System unavailable"))
        with mock.patch("storage.free_space", return_value=321):
            self.s.refresh_platform()
        self.assertEqual(self.s.platform["timezone"], "America/Detroit")
        self.assertEqual(self.s.platform["free"], 321)
        self.assertNotEqual(self.s.static_platform_at, float("-inf"))

    def test_export_uses_service_and_printer_log_names(self):
        self.s.system.usb_drive = mock.Mock(return_value={"id": "selected", "mounted": True})
        self.s.system.export_usb = mock.Mock()
        with mock.patch("storage.exportable_logs", return_value=["klippy.log", "moonraker.log"]):
            self.s.execute({"action": "export", "kind": "logs"})
        self.assertEqual(self.s.system.export_usb.call_args_list, [
            mock.call("selected", "logs", "klippy.log"),
            mock.call("selected", "logs", "moonraker.log"),
        ])
